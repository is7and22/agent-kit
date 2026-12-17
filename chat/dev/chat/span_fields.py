"""節點、模型呼叫、檢索 span 的判斷欄位：慢在等還是慢在做、錯在哪個節點、是哪一筆。

## 為什麼要注入 sink

kit 不依賴 OpenTelemetry，自己不開 span；span 由項目注入的追蹤（LangChain instrumentation、
Langfuse 這類 callback）開。本模組是一個 LangChain callback handler，依 run 算出欄位，
在那個 run 結束時呼叫項目給的 `sink(run_id, attributes)`，由項目寫上自己那個 run 的 span。

時機：sink 在 run 的結束 callback 裡呼叫。`NodeObserver` 要排在追蹤的 handler 前面
（放在 graph config 的 `callbacks`，自動注入的追蹤 handler 本來就接在最後），
span 還沒結束才寫得上。

## 屬性

鍵只能是 `SPAN_ATTRIBUTES` 裡的；值只能是數字、布林、識別字形狀的短字串（`_IDENT`），
不合的整個鍵丟掉並記 `rejected`。使用者原文、prompt、模型輸出、錯誤訊息原文都不經這裡：
錯誤只記例外類別名。

| 鍵 | 在哪種 run | 意義 |
|---|---|---|
| `kit.correlation_id` | 全部 | 項目宣告的關聯編號（一通電話、一張單）；沒給就不記 |
| `kit.queue.duration_ms` | 根、入口節點 | 項目給的排入時間到開始執行（入口節點只記第一次嘗試）；沒給排入時間就不記 |
| `kit.node.outcome` | 根、節點 | `success`、`error`、`interrupted`、`cancelled` |
| `error.type` | 根、節點 | 失敗時的例外類別名，不帶訊息 |
| `kit.node.retries` | 節點 | 這次執行前，同一步同一節點已失敗幾次（LangGraph `RetryPolicy`） |
| `gen_ai.request.model` | 模型呼叫 | 模型名（LangChain 的 `ls_model_name`） |
| `gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens` | 模型呼叫 | 模型回的用量；沒回就不記 |
| `gen_ai.response.finish_reasons` | 模型呼叫 | 結束原因（`stop`、`length`、`tool_calls`…） |
| `kit.llm.streaming` | 模型呼叫 | 這次有沒有串流 |
| `kit.llm.time_to_first_token_ms` | 模型呼叫 | 串流時開始到第一個有內容的片段（推理模型的思考片段是空字串，量到第一個可見文字）；非串流不記 |
| `kit.retrieval.requested` | 檢索 | 要求幾筆：呼叫端在 retriever 的 metadata 宣告同名鍵；沒宣告就不記 |
| `kit.retrieval.returned` | 檢索 | 回傳幾筆 |

耗時不另記：span 自己的長度就是。
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.errors import GraphBubbleUp, GraphInterrupt
from loguru import logger

#: span 屬性值的型別。tuple 只給 `gen_ai.response.finish_reasons`（OTel 的 string[]）
SpanValue = str | int | float | bool | tuple[str, ...]
#: 項目注入：把一個 run 的屬性寫上它的 span。`run_id` 是 LangChain 的 run id
SpanSink = Callable[[UUID, Mapping[str, SpanValue]], None]

CORRELATION_ID = "kit.correlation_id"
QUEUE_MS = "kit.queue.duration_ms"
OUTCOME = "kit.node.outcome"
ERROR_TYPE = "error.type"
RETRIES = "kit.node.retries"
MODEL = "gen_ai.request.model"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
FINISH_REASONS = "gen_ai.response.finish_reasons"
STREAMING = "kit.llm.streaming"
TTFT_MS = "kit.llm.time_to_first_token_ms"
RETRIEVAL_REQUESTED = "kit.retrieval.requested"
RETRIEVAL_RETURNED = "kit.retrieval.returned"

#: 白名單：鍵 → 值型別。加鍵要同時改 README 與本模組開頭的表
SPAN_ATTRIBUTES: Mapping[str, type] = {
    CORRELATION_ID: str,
    QUEUE_MS: int,
    OUTCOME: str,
    ERROR_TYPE: str,
    RETRIES: int,
    MODEL: str,
    INPUT_TOKENS: int,
    OUTPUT_TOKENS: int,
    FINISH_REASONS: tuple,
    STREAMING: bool,
    TTFT_MS: int,
    RETRIEVAL_REQUESTED: int,
    RETRIEVAL_RETURNED: int,
}

#: 字串值只能長這樣：識別字、模型名、類別名。有空白或標點的句子（原文、訊息）一律擋
_IDENT = re.compile(r"[A-Za-z0-9_.:/@+\-]{1,128}")


def _valid(key: str, value: Any) -> bool:
    kind = SPAN_ATTRIBUTES.get(key)
    if kind is None:
        return False
    if kind is bool:
        return isinstance(value, bool)
    if kind is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if kind is str:
        return isinstance(value, str) and _IDENT.fullmatch(value) is not None
    if kind is tuple:
        return isinstance(value, tuple) and all(isinstance(v, str) and _IDENT.fullmatch(v) for v in value)
    return False


def checked_attributes(attributes: Mapping[str, Any]) -> tuple[dict[str, SpanValue], tuple[str, ...]]:
    """白名單過濾：回（留下的屬性, 被擋的鍵）。被擋的值不回傳，免得記 log 時帶出原文。"""
    kept: dict[str, SpanValue] = {}
    rejected: list[str] = []
    for key, value in attributes.items():
        if _valid(key, value):
            kept[key] = value
        else:
            rejected.append(key)
    return kept, tuple(rejected)


@dataclass
class _Run:
    kind: str  # root、node、chain、llm、tool、retriever
    started: float
    attributes: dict[str, Any] = field(default_factory=dict)
    first_token: float | None = None
    retry_key: tuple[Any, ...] | None = None


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


class NodeObserver(BaseCallbackHandler):
    """一輪用一個，放進 graph config 的 `callbacks`，排在追蹤的 handler 前面。

    `correlation_id`：項目的關聯編號，要是識別字形狀（英數與 `_.:/@+-`，最長 128）。
    `enqueued_at`：任務排入項目佇列的時間，與 `clock` 同一個時鐘（預設 `time.time`，epoch 秒）。
    收集或 sink 出錯不讓這一輪失敗：吞例外、記 log。
    """

    run_inline = True
    raise_error = False

    def __init__(
        self,
        sink: SpanSink,
        *,
        correlation_id: str | None = None,
        enqueued_at: float | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__()
        if correlation_id is not None and not _IDENT.fullmatch(correlation_id):
            raise ValueError("correlation_id 要是識別字形狀：英數與 _.:/@+-，1 到 128 字")
        self._sink = sink
        self._correlation_id = correlation_id
        self._enqueued_at = enqueued_at
        self._clock = clock
        self._runs: dict[UUID, _Run] = {}
        self._parents: dict[UUID, UUID | None] = {}
        self._root: UUID | None = None
        #: 入口節點：最外層第一個 step 的節點（含它的重試）。排隊時間只記在這些節點
        self._entry_step: Any = None
        self._failures: dict[tuple[Any, ...], int] = {}
        self._interrupted = False
        #: 被白名單擋掉的鍵（含重複）。測試看它是 0
        self.rejected: list[str] = []

    # ── 小工具 ────────────────────────────────────────────────────
    def _guard(self, what: str) -> None:
        logger.exception("[span_fields] 收集失敗，這個 run 的欄位略過 | at={}", what)

    def _is_inside_node(self, parent_run_id: UUID | None) -> bool:
        seen = 0
        while parent_run_id is not None and seen < 10_000:
            run = self._runs.get(parent_run_id)
            if run is not None and run.kind == "node":
                return True
            parent_run_id = self._parents.get(parent_run_id)
            seen += 1
        return False

    def _start(self, run_id: UUID, parent_run_id: UUID | None, kind: str) -> _Run:
        self._parents[run_id] = parent_run_id
        run = _Run(kind=kind, started=self._clock())
        if self._correlation_id is not None:
            run.attributes[CORRELATION_ID] = self._correlation_id
        self._runs[run_id] = run
        return run

    def _finish(self, run_id: UUID, extra: Mapping[str, Any] | None = None) -> None:
        run = self._runs.pop(run_id, None)
        self._parents.pop(run_id, None)
        if run is None:
            return
        if run_id == self._root:
            # 一輪結束：被誤用到下一輪時，下一個根照樣認得出來
            self._root = None
            self._entry_step = None
            self._failures.clear()
            self._interrupted = False
        attributes = {**run.attributes, **(extra or {})}
        if not attributes:
            return
        kept, rejected = checked_attributes(attributes)
        if rejected:
            self.rejected.extend(rejected)
            logger.error("[span_fields] 不在白名單或值不合的屬性已丟掉 | keys={}", list(rejected))
        if not kept:
            return
        try:
            self._sink(run_id, kept)
        except Exception:  # noqa: BLE001 — 項目的 sink 出錯不能讓這一輪失敗
            logger.exception("[span_fields] sink 寫入失敗 | kind={}", run.kind)

    def _queue_ms(self, run: _Run) -> int | None:
        return None if self._enqueued_at is None else _ms(run.started - self._enqueued_at)

    # ── chain：根與節點 ───────────────────────────────────────────
    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        name: str | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            meta = metadata or {}
            node = meta.get("langgraph_node")
            if self._root is None and parent_run_id is None:
                run = self._start(run_id, parent_run_id, "root")
                self._root = run_id
                if (queue := self._queue_ms(run)) is not None:
                    run.attributes[QUEUE_MS] = queue
            elif node and name == node and not str(node).startswith("__"):
                # `__start__` 這類 LangGraph 內部節點（START 接條件邊時會發）不算節點，也不決定入口步
                top_level = not self._is_inside_node(parent_run_id)
                run = self._start(run_id, parent_run_id, "node")
                key = (parent_run_id, node, meta.get("langgraph_step"), meta.get("langgraph_checkpoint_ns"))
                run.retry_key = key
                run.attributes[RETRIES] = self._failures.get(key, 0)
                if top_level:
                    if self._entry_step is None:
                        self._entry_step = meta.get("langgraph_step")
                    # 只記第一次嘗試：重試的等待是前幾次的執行與退避，不是佇列
                    entry = meta.get("langgraph_step") == self._entry_step and not run.attributes[RETRIES]
                    if entry and (queue := self._queue_ms(run)) is not None:
                        run.attributes[QUEUE_MS] = queue
            else:
                self._start(run_id, parent_run_id, "chain")
        except Exception:  # noqa: BLE001 — 收集器不得中斷這一輪
            self._guard("on_chain_start")

    def _outcome_of(self, run_id: UUID, error: BaseException | None) -> dict[str, Any]:
        run = self._runs.get(run_id)
        if run is None or run.kind not in ("root", "node"):
            return {}
        if error is None:
            # 最外層圖自己吞掉 GraphInterrupt，根走的是正常結束：有節點停下等人，根也是 interrupted
            return {OUTCOME: "interrupted" if run.kind == "root" and self._interrupted else "success"}
        if isinstance(error, GraphInterrupt):
            self._interrupted = True
            return {OUTCOME: "interrupted"}
        if isinstance(error, GraphBubbleUp):  # 例：節點回 Command 給外層圖，是控制流程不是失敗
            return {OUTCOME: "success"}
        # GeneratorExit：串流的消費端提早結束（拿到答案就停、前端斷線），不是失敗
        if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            return {OUTCOME: "cancelled"}
        if run.retry_key is not None:
            self._failures[run.retry_key] = self._failures.get(run.retry_key, 0) + 1
        return {OUTCOME: "error", ERROR_TYPE: type(error).__name__}

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id, self._outcome_of(run_id, None))
        except Exception:  # noqa: BLE001
            self._guard("on_chain_end")

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id, self._outcome_of(run_id, error))
        except Exception:  # noqa: BLE001
            self._guard("on_chain_error")

    # ── 模型呼叫 ──────────────────────────────────────────────────
    def _llm_start(self, run_id: UUID, parent_run_id: UUID | None, metadata: dict[str, Any] | None) -> None:
        try:
            run = self._start(run_id, parent_run_id, "llm")
            model = (metadata or {}).get("ls_model_name")
            if isinstance(model, str) and model:
                run.attributes[MODEL] = model
        except Exception:  # noqa: BLE001
            self._guard("llm_start")

    def on_chat_model_start(
        self,
        serialized: Any,
        messages: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_start(run_id, parent_run_id, metadata)

    def on_llm_start(
        self,
        serialized: Any,
        prompts: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._llm_start(run_id, parent_run_id, metadata)

    def on_llm_new_token(
        self,
        token: str | list[str | dict[str, Any]],
        *,
        chunk: Any = None,
        run_id: UUID,
        **kwargs: Any,
    ) -> None:
        """串流的片段。只有內容或工具呼叫片段才算第一個字：OpenAI 這類的第一個片段常是空的。"""
        try:
            run = self._runs.get(run_id)
            if run is None or run.first_token is not None:
                return
            message = getattr(chunk, "message", None)
            if token or getattr(message, "tool_call_chunks", None):
                run.first_token = self._clock()
        except Exception:  # noqa: BLE001
            self._guard("on_llm_new_token")

    def on_llm_end(self, response: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            run = self._runs.get(run_id)
            if run is None:
                return
            extra: dict[str, Any] = {STREAMING: run.first_token is not None}
            if run.first_token is not None:
                extra[TTFT_MS] = _ms(run.first_token - run.started)
            try:
                usage = _usage(response)
                if usage is not None:
                    extra[INPUT_TOKENS], extra[OUTPUT_TOKENS] = usage
                reasons = _finish_reasons(response)
                if reasons:
                    extra[FINISH_REASONS] = reasons
            finally:  # 讀用量出錯也要交出已有的欄位、清掉這個 run
                self._finish(run_id, extra)
        except Exception:  # noqa: BLE001
            self._guard("on_llm_end")

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id)
        except Exception:  # noqa: BLE001
            self._guard("on_llm_error")

    # ── 工具與檢索 ────────────────────────────────────────────────
    def on_tool_start(
        self, serialized: Any, input_str: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kwargs: Any
    ) -> None:
        try:
            self._start(run_id, parent_run_id, "tool")
        except Exception:  # noqa: BLE001
            self._guard("on_tool_start")

    def on_tool_end(self, output: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id)
        except Exception:  # noqa: BLE001
            self._guard("on_tool_end")

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id)
        except Exception:  # noqa: BLE001
            self._guard("on_tool_error")

    def on_retriever_start(
        self,
        serialized: Any,
        query: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        try:
            run = self._start(run_id, parent_run_id, "retriever")
            requested = (metadata or {}).get(RETRIEVAL_REQUESTED)
            if isinstance(requested, int) and not isinstance(requested, bool):
                run.attributes[RETRIEVAL_REQUESTED] = requested
        except Exception:  # noqa: BLE001
            self._guard("on_retriever_start")

    def on_retriever_end(self, documents: Any, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id, {RETRIEVAL_RETURNED: len(documents or ())})
        except Exception:  # noqa: BLE001
            self._guard("on_retriever_end")

    def on_retriever_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        try:
            self._finish(run_id)
        except Exception:  # noqa: BLE001
            self._guard("on_retriever_error")


def _usage(response: Any) -> tuple[int, int] | None:
    """`LLMResult` 的輸入、輸出 token：先看訊息的 `usage_metadata`，再看 `llm_output`；都沒有回 None。"""
    found = False
    input_tokens = output_tokens = 0
    for generations in getattr(response, "generations", None) or []:
        for gen in generations:
            usage = getattr(getattr(gen, "message", None), "usage_metadata", None)
            if usage:
                found = True
                input_tokens += int(usage.get("input_tokens") or 0)
                output_tokens += int(usage.get("output_tokens") or 0)
    if found:
        return input_tokens, output_tokens
    llm_output = getattr(response, "llm_output", None) or {}
    usage = llm_output.get("token_usage") or llm_output.get("usage")
    if isinstance(usage, Mapping):
        return (
            int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
        )
    return None


def _finish_reasons(response: Any) -> tuple[str, ...]:
    """各 generation 的結束原因，去重保序。取 `generation_info` 或訊息的 `response_metadata`。"""
    out: list[str] = []
    for generations in getattr(response, "generations", None) or []:
        for gen in generations:
            info = getattr(gen, "generation_info", None) or {}
            meta = getattr(getattr(gen, "message", None), "response_metadata", None) or {}
            reason = info.get("finish_reason") or meta.get("finish_reason") or meta.get("stop_reason")
            if isinstance(reason, str) and reason and reason not in out:
                out.append(reason)
    return tuple(out)


__all__ = [
    "SPAN_ATTRIBUTES",
    "NodeObserver",
    "SpanSink",
    "SpanValue",
    "checked_attributes",
]
