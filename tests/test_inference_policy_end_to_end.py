"""端到端：`build_llm()` 造的模型對著假伺服器跑，驗超載、優先序 header 與時限。

假伺服器是真的 TCP 上的 HTTP/1.1：數實際收到幾次請求、看得到用戶端什麼時候關連線。
不用 mock 的 transport，因為要驗的正是 SDK 會不會偷偷重試、逾時會不會真的關連線。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from typing import Any, TypedDict

import openai
import pytest
from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph

from dev.contracts.inference import (
    PRIORITY_HEADER,
    InferenceError,
    InferenceModelError,
    InferenceOverloaded,
    InferencePriority,
    InferenceTimeout,
    call_policy,
    with_call_policy,
)
from dev.infra.llm_errors import LlmFailure, classify_failure
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm

_COMPLETION = {
    "id": "cmpl-test",
    "object": "chat.completion",
    "created": 0,
    "model": "model-test",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}
_CHUNK = {
    "id": "cmpl-test",
    "object": "chat.completion.chunk",
    "created": 0,
    "model": "model-test",
    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "o"}, "finish_reason": None}],
}


@dataclass
class Received:
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass
class Reply:
    """假伺服器對一個請求怎麼回。`hang=True`：不回，等用戶端關連線。"""

    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] | None = None
    delay: float = 0.0
    hang: bool = False
    stream_then_hang: bool = False


@dataclass
class FakeServer:
    replies: Callable[[int, Received], Reply]
    requests: list[Received] = field(default_factory=list)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                lines = head.decode("latin-1").split("\r\n")
                headers = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                raw = await reader.readexactly(int(headers.get("content-length", "0")))
                received = Received(headers, json.loads(raw or b"{}"))
                self.requests.append(received)
                reply = self.replies(len(self.requests), received)
                if reply.hang or reply.stream_then_hang:
                    if reply.stream_then_hang:
                        writer.write(
                            b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n"
                            + f"data: {json.dumps(_CHUNK)}\n\n".encode()
                        )
                        await writer.drain()
                    await reader.read()  # 讀到 EOF：用戶端關了連線
                    self.disconnected.set()
                    return
                if reply.delay:
                    await asyncio.sleep(reply.delay)
                payload = json.dumps(reply.body if reply.body is not None else _COMPLETION).encode()
                extra = "".join(f"{k}: {v}\r\n" for k, v in reply.headers.items())
                writer.write(
                    f"HTTP/1.1 {reply.status} X\r\ncontent-type: application/json\r\n"
                    f"content-length: {len(payload)}\r\n{extra}\r\n".encode()
                    + payload
                )
                await writer.drain()
        finally:
            writer.close()


@pytest.fixture
async def serve() -> AsyncIterator[Callable[[Callable[[int, Received], Reply]], Any]]:
    servers: list[asyncio.Server] = []

    async def start(replies: Callable[[int, Received], Reply]) -> FakeServer:
        fake = FakeServer(replies)
        server = await asyncio.start_server(fake._handle, "127.0.0.1", 0)
        fake.port = server.sockets[0].getsockname()[1]
        servers.append(server)
        return fake

    yield start
    for server in servers:
        server.close()


def _llm(url: str, **overrides: Any) -> Any:
    spec = LlmSpec(
        provider=LlmProvider.OPENAI_COMPATIBLE,
        model="model-test",
        api_key="test-key",
        api_base=url,
        timeout=30,
        max_retries=2,  # SDK 有重試額度，才驗得出「超載不重試」是 kit 關掉的
    )
    return build_llm(replace(spec, **overrides))


def _always(reply: Reply) -> Callable[[int, Received], Reply]:
    return lambda _n, _r: reply


# ── 超載 ─────────────────────────────────────────────────────────────


async def test_429_is_overloaded_with_retry_after_and_sent_once(serve: Any) -> None:
    fake = await serve(_always(Reply(status=429, headers={"retry-after": "3"}, body={"error": {"message": "busy"}})))
    with pytest.raises(InferenceOverloaded) as info:
        await _llm(fake.url).ainvoke([HumanMessage(content="hi")])
    assert info.value.retry_after == 3
    assert info.value.status_code == 429
    assert len(fake.requests) == 1  # 會紅：SDK 照 max_retries=2 重試就是 3 次
    # 原本 except openai.RateLimitError 的程式照舊接得到；舊的分類照舊
    assert isinstance(info.value, openai.RateLimitError)
    assert classify_failure(info.value) is LlmFailure.RATE_LIMITED


async def test_503_is_overloaded_and_not_retried(serve: Any) -> None:
    fake = await serve(_always(Reply(status=503, body={"error": {"message": "down"}})))
    with pytest.raises(InferenceOverloaded) as info:
        await _llm(fake.url).ainvoke([HumanMessage(content="hi")])
    assert info.value.status_code == 503
    assert info.value.retry_after is None
    assert len(fake.requests) == 1


async def test_retry_overloaded_hands_429_back_to_sdk(serve: Any) -> None:
    fake = await serve(_always(Reply(status=429, headers={"retry-after-ms": "10"}, body={"error": {"message": "x"}})))
    with pytest.raises(InferenceOverloaded):
        await _llm(fake.url, retry_overloaded=True).ainvoke([HumanMessage(content="hi")])
    assert len(fake.requests) == 3


async def test_other_status_is_model_error(serve: Any) -> None:
    fake = await serve(_always(Reply(status=400, body={"error": {"message": "bad"}})))
    with pytest.raises(InferenceModelError) as info:
        await _llm(fake.url).ainvoke([HumanMessage(content="hi")])
    assert info.value.status_code == 400
    assert isinstance(info.value, openai.BadRequestError)


def test_sync_overloaded_is_translated() -> None:
    """同步路徑也換錯誤類；送不出去（沒有伺服器）是一般模型錯誤，不是超載也不是逾時。"""
    llm = _llm("http://127.0.0.1:9/v1", max_retries=0)
    with pytest.raises(InferenceModelError) as info:
        llm.invoke([HumanMessage(content="hi")])
    assert isinstance(info.value, openai.APIConnectionError)


def test_three_classes_are_distinct() -> None:
    classes = [InferenceOverloaded, InferenceTimeout, InferenceModelError]
    for a in classes:
        assert issubclass(a, InferenceError)
        for b in classes:
            assert a is b or not issubclass(a, b)


# ── 優先序 header ────────────────────────────────────────────────────


async def test_call_level_priority_header(serve: Any) -> None:
    fake = await serve(_always(Reply()))
    llm = _llm(fake.url)
    await llm.ainvoke([HumanMessage(content="a")])
    with call_policy(priority=InferencePriority.CRITICAL):
        await llm.ainvoke([HumanMessage(content="b")])
    with call_policy(priority="sheddable"), call_policy(priority="standard"):
        # 同步路徑一樣帶；內層優先。放到執行緒跑，假伺服器在這個事件迴圈上（to_thread 會帶 context）
        await asyncio.to_thread(llm.invoke, [HumanMessage(content="c")])
    assert PRIORITY_HEADER not in fake.requests[0].headers
    assert fake.requests[1].headers[PRIORITY_HEADER] == "critical"
    assert fake.requests[2].headers[PRIORITY_HEADER] == "standard"


class _State(TypedDict, total=False):
    log: list[str]


def _two_node_graph(llm: Any, *, second: Callable[..., Any] | None = None, first_sleep: float = 0.0) -> Any:
    async def first(state: _State) -> _State:
        if first_sleep:
            await asyncio.sleep(first_sleep)
        await llm.ainvoke([HumanMessage(content="first")])
        return {"log": [*state.get("log", []), "first"]}

    async def plain_second(state: _State) -> _State:
        await llm.ainvoke([HumanMessage(content="second")])
        return {"log": [*state.get("log", []), "second"]}

    builder = StateGraph(_State)
    builder.add_node("first", first)
    builder.add_node("second", second or plain_second)
    builder.add_edge(START, "first")
    builder.add_edge("first", "second")
    builder.add_edge("second", END)
    return builder.compile()


async def test_graph_and_node_priority(serve: Any) -> None:
    fake = await serve(_always(Reply()))
    llm = _llm(fake.url)

    async def second(state: _State) -> _State:
        await llm.ainvoke([HumanMessage(content="second")])
        return {}

    graph = _two_node_graph(llm, second=with_call_policy(second, priority=InferencePriority.CRITICAL))
    with call_policy(priority=InferencePriority.SHEDDABLE):
        await graph.ainvoke({})
    by_node = {r.body["messages"][0]["content"]: r.headers.get(PRIORITY_HEADER) for r in fake.requests}
    assert by_node == {"first": "sheddable", "second": "critical"}

    fake.requests.clear()
    await _two_node_graph(llm).ainvoke({})
    assert [r.headers.get(PRIORITY_HEADER) for r in fake.requests] == [None, None]


# ── 時限 ─────────────────────────────────────────────────────────────


async def test_graph_deadline_bounds_last_node_and_closes_connection(serve: Any) -> None:
    """整張圖 2 秒，第一個節點用掉 1.5 秒；第二個節點宣告了 10 秒，模型呼叫仍只剩約 0.5 秒。"""
    fake = await serve(lambda n, r: Reply(hang=True) if r.body["messages"][0]["content"] == "second" else Reply())
    llm = _llm(fake.url)
    spent: dict[str, float] = {}

    async def second(state: _State) -> _State:
        started = time.monotonic()
        try:
            await llm.ainvoke([HumanMessage(content="second")])
        finally:
            spent["second"] = time.monotonic() - started
        return {}

    graph = _two_node_graph(llm, second=with_call_policy(second, timeout_s=10), first_sleep=1.5)
    started = time.monotonic()
    with pytest.raises(InferenceTimeout), call_policy(timeout_s=2):
        await graph.ainvoke({})
    assert time.monotonic() - started < 2.4
    assert spent["second"] <= 0.5 + 0.15  # 會紅：只看節點時限就是 10 秒
    await asyncio.wait_for(fake.disconnected.wait(), 1)  # 會紅：只丟例外、不關連線


async def test_streaming_deadline_closes_connection(serve: Any) -> None:
    fake = await serve(_always(Reply(stream_then_hang=True)))
    llm = _llm(fake.url, streaming=True)
    chunks = []
    with pytest.raises(InferenceTimeout), call_policy(timeout_s=0.5):
        async for chunk in llm.astream([HumanMessage(content="hi")]):
            chunks.append(chunk)
    assert chunks  # 第一段收到了，卡在第二段
    await asyncio.wait_for(fake.disconnected.wait(), 1)
    assert len(fake.requests) == 1


async def test_passed_deadline_sends_nothing(serve: Any) -> None:
    fake = await serve(_always(Reply()))
    llm = _llm(fake.url)
    with call_policy(timeout_s=0.01):
        await asyncio.sleep(0.05)
        with pytest.raises(InferenceTimeout):
            await llm.ainvoke([HumanMessage(content="hi")])
        with pytest.raises(InferenceTimeout):
            llm.invoke([HumanMessage(content="hi")])  # 同步路徑：送出前的鉤子擋下
    assert fake.requests == []


async def test_node_timeout_without_graph_deadline(serve: Any) -> None:
    fake = await serve(_always(Reply(delay=1.0)))
    llm = _llm(fake.url)

    async def slow(state: _State) -> _State:
        await llm.ainvoke([HumanMessage(content="x")])
        return {}

    builder = StateGraph(_State)
    builder.add_node("slow", with_call_policy(slow, timeout_s=0.3))
    builder.add_edge(START, "slow")
    builder.add_edge("slow", END)
    started = time.monotonic()
    with pytest.raises(InferenceTimeout) as info:
        await builder.compile().ainvoke({})
    assert time.monotonic() - started < 0.8
    assert classify_failure(info.value) is LlmFailure.UNAVAILABLE
