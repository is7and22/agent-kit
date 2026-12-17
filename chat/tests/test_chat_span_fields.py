"""`NodeObserver`：節點、模型呼叫、檢索 run 的判斷欄位經 sink 寫上 span。

假 tracer 模仿項目的追蹤 handler：run 開始時開 span、結束時關 span；sink 只能寫還開著的 span，
寫到已關的記進 `lost`（真的 OpenTelemetry span 結束後 set_attribute 會被忽略，不報錯）。
"""

from __future__ import annotations

import operator
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict
from uuid import UUID

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.documents import Document
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.retrievers import BaseRetriever
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from dev.chat.span_fields import SPAN_ATTRIBUTES, NodeObserver, SpanValue, checked_attributes

USER_TEXT = "請幫我查 王小明 的假資料 FAKE-0000"


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@dataclass
class _Span:
    kind: str
    name: str
    start: float
    end: float | None = None
    attributes: dict[str, SpanValue] = field(default_factory=dict)


class _FakeTracer(BaseCallbackHandler):
    """依 run id 開關 span 的假追蹤。"""

    run_inline = True

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.spans: dict[UUID, _Span] = {}
        self.lost: list[UUID] = []

    def sink(self, run_id: UUID, attributes: Any) -> None:
        span = self.spans.get(run_id)
        if span is None or span.end is not None:
            self.lost.append(run_id)
            return
        span.attributes.update(attributes)

    def _open(self, run_id: UUID, kind: str, name: str | None) -> None:
        self.spans[run_id] = _Span(kind=kind, name=name or "?", start=self.clock())

    def _close(self, run_id: UUID) -> None:
        if run_id in self.spans:
            self.spans[run_id].end = self.clock()

    def on_chain_start(self, serialized: Any, inputs: Any, *, run_id: UUID, name: str | None = None, **kw: Any) -> None:
        self._open(run_id, "chain", name)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def on_chat_model_start(self, serialized: Any, messages: Any, *, run_id: UUID, **kw: Any) -> None:
        self._open(run_id, "llm", "chat")

    def on_llm_end(self, response: Any, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def on_tool_start(self, serialized: Any, input_str: Any, *, run_id: UUID, name: str | None = None, **kw: Any) -> None:
        self._open(run_id, "tool", name)

    def on_tool_end(self, output: Any, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def on_retriever_start(self, serialized: Any, query: Any, *, run_id: UUID, **kw: Any) -> None:
        self._open(run_id, "retriever", "retriever")

    def on_retriever_end(self, documents: Any, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id)

    def of(self, name: str) -> list[_Span]:
        return [s for s in self.spans.values() if s.name == name]


class _FakeModel(BaseChatModel):
    """假模型：非串流花 3 秒；串流第一個片段前 1 秒，之後每片 5 秒。回答照抄使用者原文（守衛測試要它）。"""

    clock: Any
    model: str = "fake-model-1"

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _reply(self, messages: list[BaseMessage]) -> str:
        return f"收到：{messages[-1].content}"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        self.clock.now += 3
        message = AIMessage(
            content=self._reply(messages),
            usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18},
            response_metadata={"finish_reason": "stop"},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any
    ) -> Iterator[ChatGenerationChunk]:
        words = self._reply(messages).split(" ")
        for i, word in enumerate(words):
            self.clock.now += 1 if i == 0 else 5
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=word + " "))
            if run_manager:
                run_manager.on_llm_new_token(chunk.text, chunk=chunk)
            yield chunk
        yield ChatGenerationChunk(
            message=AIMessageChunk(content="", response_metadata={"finish_reason": "stop"}, chunk_position="last")
        )


class _S(TypedDict):
    log: Annotated[list[str], operator.add]


def _graph(*nodes: tuple[str, Any], retry: RetryPolicy | None = None) -> Any:
    g = StateGraph(_S)
    previous = START
    for name, fn in nodes:
        g.add_node(name, fn, retry_policy=retry)
        g.add_edge(previous, name)
        previous = name
    g.add_edge(previous, END)
    return g.compile()


def _run(graph: Any, observer: NodeObserver, tracer: _FakeTracer, *, observer_first: bool = True) -> None:
    callbacks = [observer, tracer] if observer_first else [tracer, observer]
    graph.invoke({"log": []}, config={"callbacks": callbacks})


def _root(tracer: _FakeTracer) -> _Span:
    return next(iter(tracer.spans.values()))


# ── 驗收 1：排隊時間＝開始執行減排入時間；沒傳就沒有 ─────────────────


def test_queue_time_is_start_minus_enqueued_and_only_on_entry_node() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)

    def first(state: _S) -> dict[str, Any]:
        clock.now += 2
        return {"log": ["first"]}

    def second(state: _S) -> dict[str, Any]:
        return {"log": ["second"]}

    observer = NodeObserver(tracer.sink, enqueued_at=996.5, clock=clock)
    _run(_graph(("first", first), ("second", second)), observer, tracer)

    assert _root(tracer).attributes["kit.queue.duration_ms"] == 3500
    assert tracer.of("first")[0].attributes["kit.queue.duration_ms"] == 3500
    # 第二個節點不是在佇列裡等，是在等前一個節點：不記排隊
    assert "kit.queue.duration_ms" not in tracer.of("second")[0].attributes
    assert tracer.lost == []


def test_without_enqueued_time_no_span_has_queue_time() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    observer = NodeObserver(tracer.sink, clock=clock)
    _run(_graph(("only", lambda s: {"log": ["x"]})), observer, tracer)

    assert all("kit.queue.duration_ms" not in s.attributes for s in tracer.spans.values())
    assert tracer.of("only")[0].attributes["kit.node.outcome"] == "success"


# ── 驗收 2：串流有第一個字的時間且小於總時間；非串流沒有 ─────────────


def test_time_to_first_token_only_when_streaming() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    model = _FakeModel(clock=clock)

    def plain(state: _S) -> dict[str, Any]:
        model.invoke([HumanMessage("a b c")])
        return {"log": ["plain"]}

    def streamed(state: _S) -> dict[str, Any]:
        "".join(str(c.content) for c in model.stream([HumanMessage("a b c")]))
        return {"log": ["streamed"]}

    observer = NodeObserver(tracer.sink, clock=clock)
    _run(_graph(("plain", plain), ("streamed", streamed)), observer, tracer)

    calls = [s for s in tracer.spans.values() if s.kind == "llm"]
    assert len(calls) == 2
    plain_call, stream_call = calls
    assert "kit.llm.time_to_first_token_ms" not in plain_call.attributes
    assert plain_call.attributes["kit.llm.streaming"] is False
    assert plain_call.attributes["gen_ai.request.model"] == "fake-model-1"
    assert plain_call.attributes["gen_ai.usage.input_tokens"] == 11
    assert plain_call.attributes["gen_ai.usage.output_tokens"] == 7
    assert plain_call.attributes["gen_ai.response.finish_reasons"] == ("stop",)

    ttft = stream_call.attributes["kit.llm.time_to_first_token_ms"]
    assert stream_call.end is not None
    total_ms = (stream_call.end - stream_call.start) * 1000
    assert ttft == 1000
    assert 0 < ttft < total_ms
    assert stream_call.attributes["kit.llm.streaming"] is True


# ── 驗收 3：kit 經 sink 交出的屬性只有白名單的鍵，字串值不帶原文 ─────


@tool
def lookup(query: str) -> str:
    """查假資料。"""
    return f"結果：{query}"


class _Retriever(BaseRetriever):
    def _get_relevant_documents(self, query: str, *, run_manager: Any = None) -> list[Document]:
        return [Document(page_content=query), Document(page_content="另一筆")]


def test_sink_only_gets_whitelisted_keys_and_no_user_text() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    model = _FakeModel(clock=clock)
    retriever = _Retriever().with_config(metadata={"kit.retrieval.requested": 5})
    received: list[dict[str, Any]] = []

    def sink(run_id: UUID, attributes: Any) -> None:
        received.append(dict(attributes))
        tracer.sink(run_id, attributes)

    def ask(state: _S) -> dict[str, Any]:
        model.invoke([HumanMessage(USER_TEXT)])
        "".join(str(c.content) for c in model.stream([HumanMessage(USER_TEXT)]))
        lookup.invoke({"query": USER_TEXT})
        retriever.invoke(USER_TEXT)
        return {"log": [USER_TEXT]}

    def fail(state: _S) -> dict[str, Any]:
        raise ValueError(f"找不到 {USER_TEXT}")

    observer = NodeObserver(sink, correlation_id="fake-call-001", enqueued_at=999.0, clock=clock)
    with pytest.raises(ValueError):
        _run(_graph(("ask", ask), ("fail", fail)), observer, tracer)

    assert received, "sink 一次都沒被呼叫"
    assert observer.rejected == []
    words = [w for w in USER_TEXT.split(" ") if w]
    for attributes in received:
        assert set(attributes) <= set(SPAN_ATTRIBUTES)
        for value in attributes.values():
            texts = value if isinstance(value, tuple) else (value,)
            for text in texts:
                if isinstance(text, str):
                    assert not any(w in text for w in words), text
    retrieval = next(s for s in tracer.spans.values() if s.kind == "retriever")
    assert retrieval.attributes["kit.retrieval.requested"] == 5
    assert retrieval.attributes["kit.retrieval.returned"] == 2


def test_guard_drops_unknown_keys_and_prose_values() -> None:
    kept, rejected = checked_attributes({
        "kit.node.outcome": "success",
        "gen_ai.prompt": USER_TEXT,
        "error.type": "找不到 這筆",
        "kit.node.retries": True,
        "kit.correlation_id": "fake-001",
    })
    assert kept == {"kit.node.outcome": "success", "kit.correlation_id": "fake-001"}
    assert set(rejected) == {"gen_ai.prompt", "error.type", "kit.node.retries"}


def test_correlation_id_must_look_like_an_identifier() -> None:
    with pytest.raises(ValueError):
        NodeObserver(lambda run_id, attributes: None, correlation_id=USER_TEXT)


# ── 驗收 4：關聯編號在根與所有子 span；例外只記類別名 ────────────────


def test_correlation_id_on_every_span_and_error_has_class_only() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    model = _FakeModel(clock=clock)

    def ask(state: _S) -> dict[str, Any]:
        model.invoke([HumanMessage("hi")])
        lookup.invoke({"query": "x"})
        return {"log": ["ask"]}

    def fail(state: _S) -> dict[str, Any]:
        raise KeyError(f"secret {USER_TEXT}")

    observer = NodeObserver(tracer.sink, correlation_id="fake-ticket-42", clock=clock)
    with pytest.raises(KeyError):
        _run(_graph(("ask", ask), ("fail", fail)), observer, tracer)

    assert tracer.lost == []
    assert len(tracer.spans) > 4
    assert all(s.attributes.get("kit.correlation_id") == "fake-ticket-42" for s in tracer.spans.values())
    failed = tracer.of("fail")[0].attributes
    assert failed["kit.node.outcome"] == "error"
    assert failed["error.type"] == "KeyError"
    assert _root(tracer).attributes["kit.node.outcome"] == "error"
    assert tracer.of("ask")[0].attributes["kit.node.outcome"] == "success"
    assert all(USER_TEXT not in str(v) for s in tracer.spans.values() for v in s.attributes.values())


def test_retries_count_prior_failed_attempts_of_the_same_step() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    attempts = {"n": 0}

    def flaky(state: _S) -> dict[str, Any]:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TimeoutError("fake timeout")
        return {"log": ["ok"]}

    observer = NodeObserver(tracer.sink, clock=clock)
    policy = RetryPolicy(max_attempts=3, initial_interval=0.0, jitter=False, retry_on=TimeoutError)
    _run(_graph(("flaky", flaky), retry=policy), observer, tracer)

    runs = [s.attributes for s in tracer.of("flaky")]
    assert [(a["kit.node.retries"], a["kit.node.outcome"]) for a in runs] == [(0, "error"), (1, "error"), (2, "success")]
    assert runs[0]["error.type"] == "TimeoutError"


# ── 順序：收集器排在追蹤 handler 後面時，屬性寫不上 span ─────────────


def test_observer_after_tracer_loses_attributes() -> None:
    """排錯順序會靜默失效：這條守住「順序對才寫得上」，假 tracer 也真的會擋已結束的 span。"""
    clock = _Clock(1000.0)
    right = _FakeTracer(clock)
    _run(_graph(("only", lambda s: {"log": ["x"]})), NodeObserver(right.sink, correlation_id="fake-1", clock=clock), right)
    assert right.lost == []
    assert right.of("only")[0].attributes["kit.node.outcome"] == "success"

    wrong = _FakeTracer(clock)
    observer = NodeObserver(wrong.sink, correlation_id="fake-1", clock=clock)
    _run(_graph(("only", lambda s: {"log": ["x"]})), observer, wrong, observer_first=False)
    assert wrong.lost, "排在 tracer 後面時 sink 應該寫到已結束的 span"
    assert all(not s.attributes for s in wrong.spans.values())


def test_sink_failure_does_not_fail_the_turn() -> None:
    def broken(run_id: UUID, attributes: Any) -> None:
        raise RuntimeError("sink down")

    graph = _graph(("only", lambda s: {"log": ["x"]}))
    result = graph.invoke({"log": []}, config={"callbacks": [NodeObserver(broken, correlation_id="fake-1")]})
    assert result == {"log": ["x"]}


# ── 審查補的邊角：Send、START 條件邊、中斷、提早結束、入口重試 ──────


def test_send_tasks_count_retries_separately() -> None:
    from langgraph.types import Send

    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    failed: set[int] = set()

    def work(state: dict[str, Any]) -> dict[str, Any]:
        if state["i"] not in failed:
            failed.add(state["i"])
            raise TimeoutError("fake")
        return {"log": [str(state["i"])]}

    g = StateGraph(_S)
    g.add_node("work", work, retry_policy=RetryPolicy(max_attempts=2, initial_interval=0.0, jitter=False,
                                                       retry_on=TimeoutError))
    g.add_conditional_edges(START, lambda s: [Send("work", {"i": i}) for i in range(3)])
    g.add_edge("work", END)
    _run(g.compile(), NodeObserver(tracer.sink, clock=clock), tracer)

    runs = sorted((s.attributes["kit.node.outcome"], s.attributes["kit.node.retries"]) for s in tracer.of("work"))
    assert runs == [("error", 0)] * 3 + [("success", 1)] * 3


def test_conditional_start_does_not_take_the_entry_queue_time() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    g = StateGraph(_S)
    g.add_node("a", lambda s: {"log": ["a"]})
    g.add_conditional_edges(START, lambda s: "a")
    g.add_edge("a", END)
    _run(g.compile(), NodeObserver(tracer.sink, enqueued_at=998.0, clock=clock), tracer)

    assert tracer.of("a")[0].attributes["kit.queue.duration_ms"] == 2000
    assert all("kit.node.outcome" not in s.attributes for s in tracer.of("__start__"))


def test_entry_node_retry_has_queue_time_only_on_first_attempt() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    attempts = {"n": 0}

    def flaky(state: _S) -> dict[str, Any]:
        attempts["n"] += 1
        clock.now += 1
        if attempts["n"] < 2:
            raise TimeoutError("fake")
        return {"log": ["ok"]}

    policy = RetryPolicy(max_attempts=2, initial_interval=0.0, jitter=False, retry_on=TimeoutError)
    _run(_graph(("flaky", flaky), retry=policy), NodeObserver(tracer.sink, enqueued_at=999.0, clock=clock), tracer)
    queues = [s.attributes.get("kit.queue.duration_ms") for s in tracer.of("flaky")]
    assert queues == [1000, None]


def test_root_is_interrupted_when_a_node_waits_for_a_person() -> None:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import interrupt

    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)

    def ask(state: _S) -> dict[str, Any]:
        interrupt({"type": "confirm"})
        return {"log": ["never"]}

    g = StateGraph(_S)
    g.add_node("ask", ask)
    g.add_edge(START, "ask")
    g.add_edge("ask", END)
    graph = g.compile(checkpointer=InMemorySaver())
    graph.invoke({"log": []}, config={"callbacks": [NodeObserver(tracer.sink, clock=clock), tracer],
                                      "configurable": {"thread_id": "fake-thread"}})

    assert tracer.of("ask")[0].attributes["kit.node.outcome"] == "interrupted"
    assert _root(tracer).attributes["kit.node.outcome"] == "interrupted"


async def test_consumer_stopping_a_stream_early_is_cancelled_not_error() -> None:
    clock = _Clock(1000.0)
    tracer = _FakeTracer(clock)
    graph = _graph(("a", lambda s: {"log": ["a"]}), ("b", lambda s: {"log": ["b"]}))
    stream = graph.astream({"log": []}, config={"callbacks": [NodeObserver(tracer.sink, clock=clock), tracer]})
    async for _ in stream:
        break
    await stream.aclose()

    root = _root(tracer).attributes
    assert root["kit.node.outcome"] == "cancelled"
    assert "error.type" not in root
