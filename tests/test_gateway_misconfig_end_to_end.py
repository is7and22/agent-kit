"""端到端：閘道回應碼表的每一種錯誤回應，`build_llm()` 造的模型丟哪一類。

對照的是 infra-kit endpoint-picker README「回應碼」一節：同一個 503 有四種意義，只看
狀態碼分不出來，要看 `Retry-After`、body 是 JSON 還是純文字、純文字的內容。

假伺服器是真的 TCP 上的 HTTP/1.1，數實際收到幾次請求：要驗的是 SDK 會不會重試設定錯。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, TypedDict
from uuid import UUID

import httpx
import openai
import pytest
from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph

from dev.chat.span_fields import ERROR_TYPE, NodeObserver
from dev.contracts.inference import (
    InferenceError,
    InferenceMisconfigured,
    InferenceModelError,
    InferenceOverloaded,
    InferenceTimeout,
)
from dev.infra.llm_errors import to_inference_error
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm


@dataclass(frozen=True)
class Row:
    """回應碼表的一列：假伺服器怎麼回，kit 該丟哪一類。"""

    name: str
    status: int
    body: bytes
    content_type: str
    expected: type[InferenceError]
    retry_after: str | None = None


def _json(error_type: str) -> bytes:
    return json.dumps({"error": {"message": "x", "type": error_type}}).encode()


PICKER_429 = Row("429 picker 飽和", 429, _json("overloaded"), "application/json", InferenceOverloaded, "1")
VLLM_429 = Row("429 vLLM 限流", 429, _json("RateLimitError"), "application/json", InferenceOverloaded)
PICKER_503 = Row("503 picker 全部摘除", 503, _json("unavailable"), "application/json", InferenceOverloaded, "1")
NO_BACKENDS = Row("503 閘道 no backends available", 503, b"no backends available", "text/plain", InferenceMisconfigured)
REFUSED = Row("503 閘道 connection refused", 503, b"connection refused", "text/plain", InferenceOverloaded)
VLLM_503 = Row("503 vLLM", 503, _json("InternalServerError"), "application/json", InferenceOverloaded)
EXT_PROC = Row("500 閘道 external processing failed", 500, b"external processing failed", "text/plain",
               InferenceModelError)
GW_TIMEOUT = Row("504 閘道 request timeout", 504, b"request timeout", "text/plain", InferenceTimeout)
OTHER_504_TEXT = Row("504 其他純文字", 504, b"gateway timeout", "text/plain", InferenceModelError)
OTHER_504_JSON = Row("504 JSON", 504, _json("request timeout"), "application/json", InferenceModelError)
NO_ROUTE = Row("404 閘道 route not found", 404, b"route not found", "text/plain", InferenceMisconfigured)
VLLM_400 = Row("400 vLLM", 400, _json("BadRequestError"), "application/json", InferenceModelError)

TABLE = [
    PICKER_429, VLLM_429, PICKER_503, NO_BACKENDS, REFUSED, VLLM_503, EXT_PROC, GW_TIMEOUT, OTHER_504_TEXT,
    OTHER_504_JSON, NO_ROUTE, VLLM_400,
]
FOUR_503 = [PICKER_503, NO_BACKENDS, REFUSED, VLLM_503]


@dataclass
class FakeServer:
    row: Row
    requests: int = 0
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                length = 0
                for line in head.decode("latin-1").split("\r\n")[1:]:
                    key, _, value = line.partition(":")
                    if key.strip().lower() == "content-length":
                        length = int(value)
                await reader.readexactly(length)
                self.requests += 1
                extra = f"retry-after: {self.row.retry_after}\r\n" if self.row.retry_after else ""
                # 閘道的純文字 body 照 agentgateway 的樣子帶結尾換行，驗去頭尾空白
                body = self.row.body + (b"\n" if self.row.content_type == "text/plain" else b"")
                writer.write(
                    f"HTTP/1.1 {self.row.status} X\r\ncontent-type: {self.row.content_type}\r\n"
                    f"content-length: {len(body)}\r\n{extra}\r\n".encode()
                    + body
                )
                await writer.drain()
        finally:
            writer.close()


@pytest.fixture
async def serve() -> AsyncIterator[Callable[[Row], Any]]:
    servers: list[asyncio.Server] = []

    async def start(row: Row) -> FakeServer:
        fake = FakeServer(row)
        server = await asyncio.start_server(fake.handle, "127.0.0.1", 0)
        fake.port = server.sockets[0].getsockname()[1]
        servers.append(server)
        return fake

    yield start
    for server in servers:
        server.close()


def _llm(url: str, **overrides: Any) -> Any:
    fields: dict[str, Any] = {
        "provider": LlmProvider.OPENAI_COMPATIBLE,
        "model": "model-test",
        "api_key": "test-key",
        "api_base": url,
        "timeout": 30,
        "max_retries": 2,  # SDK 有重試額度，才驗得出設定錯不重試是 kit 關掉的
    }
    return build_llm(LlmSpec(**(fields | overrides)))


_MSG = [HumanMessage(content="hi")]


async def _ainvoke(llm: Any) -> None:
    await llm.ainvoke(_MSG)


async def _invoke(llm: Any) -> None:
    # 假伺服器在這個事件迴圈上，同步呼叫放到執行緒跑
    await asyncio.to_thread(llm.invoke, _MSG)


async def _astream(llm: Any) -> None:
    async for _ in llm.astream(_MSG):
        pass


async def _stream(llm: Any) -> None:
    await asyncio.to_thread(lambda: list(llm.stream(_MSG)))


PATHS = {"ainvoke": _ainvoke, "invoke": _invoke, "astream": _astream, "stream": _stream}


async def _raised(llm: Any, path: str) -> InferenceError:
    with pytest.raises(InferenceError) as info:
        await PATHS[path](llm)
    return info.value


# ── 驗收 1：回應碼表逐列 ─────────────────────────────────────────────


@pytest.mark.parametrize("row", TABLE, ids=lambda r: r.name)
async def test_each_row_of_the_table(serve: Any, row: Row) -> None:
    fake = await serve(row)
    exc = await _raised(_llm(fake.url), "ainvoke")
    assert type(exc).__name__ == row.expected.__name__
    assert isinstance(exc, row.expected)
    assert exc.status_code == row.status
    if row.expected is InferenceMisconfigured:
        assert exc.detail == row.body.decode()  # type: ignore[attr-defined]
    if row.expected is InferenceOverloaded:
        assert exc.retry_after == (float(row.retry_after) if row.retry_after else None)  # type: ignore[attr-defined]


# ── 驗收 3：四種 503 走四條路徑 ──────────────────────────────────────


@pytest.mark.parametrize("path", list(PATHS))
@pytest.mark.parametrize("row", FOUR_503, ids=lambda r: r.name)
async def test_four_503s_on_every_path(serve: Any, row: Row, path: str) -> None:
    fake = await serve(row)
    streaming = path in ("astream", "stream")
    exc = await _raised(_llm(fake.url, streaming=streaming), path)
    assert isinstance(exc, row.expected), f"{path}: {type(exc).__mro__}"
    assert exc.status_code == 503
    assert fake.requests == 1


# ── 驗收 2：設定錯只送一次 ───────────────────────────────────────────


@pytest.mark.parametrize("path", list(PATHS))
@pytest.mark.parametrize("retry_overloaded", [False, True])
async def test_no_backends_is_sent_once(serve: Any, path: str, retry_overloaded: bool) -> None:
    fake = await serve(NO_BACKENDS)
    llm = _llm(fake.url, retry_overloaded=retry_overloaded, streaming=path in ("astream", "stream"))
    exc = await _raised(llm, path)
    assert isinstance(exc, InferenceMisconfigured)
    assert fake.requests == 1  # 會紅：SDK 照 max_retries=2 重試 503 就是 3 次


async def test_refused_is_still_handed_back_to_sdk_when_retry_overloaded(serve: Any) -> None:
    """對照組：同是 503 純文字的 connection refused 照舊交回 SDK 重試。"""
    fake = await serve(REFUSED)
    exc = await _raised(_llm(fake.url, retry_overloaded=True, max_retries=1), "ainvoke")
    assert isinstance(exc, InferenceOverloaded)
    assert fake.requests == 2


# ── 閘道逾時：歸逾時、只送一次；其他 504 照舊 ────────────────────────


@pytest.mark.parametrize("path", list(PATHS))
@pytest.mark.parametrize("retry_overloaded", [False, True])
async def test_gateway_timeout_is_sent_once(serve: Any, path: str, retry_overloaded: bool) -> None:
    fake = await serve(GW_TIMEOUT)
    llm = _llm(fake.url, retry_overloaded=retry_overloaded, streaming=path in ("astream", "stream"))
    exc = await _raised(llm, path)
    assert isinstance(exc, InferenceTimeout), f"{path}: {type(exc).__mro__}"
    assert isinstance(exc, openai.InternalServerError)
    assert exc.status_code == 504
    assert fake.requests == 1  # 會紅：SDK 照 max_retries=2 重試 504 就是 3 次


@pytest.mark.parametrize("row", [OTHER_504_TEXT, OTHER_504_JSON], ids=lambda r: r.name)
async def test_other_504_is_still_retried(serve: Any, row: Row) -> None:
    """對照組：不是閘道 `request timeout` 的 504 照舊交回 SDK 重試、歸一般模型錯誤。"""
    fake = await serve(row)
    exc = await _raised(_llm(fake.url, max_retries=1), "ainvoke")
    assert type(exc).__name__ == "InferenceModelError"
    assert fake.requests == 2


# ── 驗收 4：同時是 openai 原例外 ─────────────────────────────────────


@pytest.mark.parametrize(
    ("row", "openai_cls"),
    [(NO_BACKENDS, openai.InternalServerError), (NO_ROUTE, openai.NotFoundError)],
    ids=lambda v: v.name if isinstance(v, Row) else v.__name__,
)
async def test_misconfigured_is_also_the_openai_exception(serve: Any, row: Row, openai_cls: type) -> None:
    fake = await serve(row)
    exc = await _raised(_llm(fake.url), "ainvoke")
    assert isinstance(exc, openai_cls)
    assert isinstance(exc, openai.APIStatusError)
    assert exc.response.status_code == row.status  # type: ignore[attr-defined]
    assert isinstance(exc.__cause__, openai_cls) and not isinstance(exc.__cause__, InferenceError)


def test_four_classes_are_distinct() -> None:
    classes = [InferenceOverloaded, InferenceTimeout, InferenceMisconfigured, InferenceModelError]
    for a in classes:
        assert issubclass(a, InferenceError)
        for b in classes:
            assert a is b or not issubclass(a, b)


def test_json_body_with_the_same_words_is_not_misconfigured() -> None:
    """分辨靠純文字 body：JSON 的 body 就算字一樣也不是閘道回的。"""
    request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions")
    response = httpx.Response(503, request=request)
    exc = openai.InternalServerError("x", response=response, body={"error": "no backends available"})
    assert isinstance(to_inference_error(exc), InferenceOverloaded)
    plain = openai.InternalServerError("x", response=response, body="no backends available")
    assert isinstance(to_inference_error(plain), InferenceMisconfigured)


# ── 觀測：節點的錯誤類欄位分得出設定錯與超載 ─────────────────────────


class _State(TypedDict, total=False):
    done: bool


@pytest.mark.parametrize("row", [NO_BACKENDS, REFUSED], ids=lambda r: r.name)
async def test_node_observer_records_the_class(serve: Any, row: Row) -> None:
    fake = await serve(row)
    llm = _llm(fake.url)

    async def answer(state: _State) -> _State:
        await llm.ainvoke(_MSG)
        return {"done": True}

    builder = StateGraph(_State)
    builder.add_node("answer", answer)
    builder.add_edge(START, "answer")
    builder.add_edge("answer", END)
    written: dict[UUID, dict[str, Any]] = {}
    observer = NodeObserver(lambda run_id, attrs: written.setdefault(run_id, {}).update(attrs))
    with pytest.raises(InferenceError):
        await builder.compile().ainvoke({}, {"callbacks": [observer]})
    types = {attrs.get(ERROR_TYPE) for attrs in written.values()} - {None}
    assert types == {row.expected.__name__}

