"""`record_turns` 與 `build_record_router`：不要資料庫，用記憶體裡的假 store。

真的 Postgres 走一輪在 `tests/test_record_end_to_end.py`。
"""

from __future__ import annotations

import itertools
import json
import operator
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult, LLMResult
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import namespaced_thread_id, to_agui_events
from dev.chat.declare import emit_flywheel_signal
from dev.chat.record import ANSWER_RECORDED_EVENT, build_record_router, record_turns
from dev.chat.turn_timing import TurnTimingCollector, _usage
from dev.record import (
    Actor,
    AgentVersion,
    Answer,
    NewAnswer,
    Signal,
    SignalKind,
    TurnKind,
    TurnTiming,
)
from dev.record.model import SOURCE_OF_KIND

VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
KEY = namespaced_thread_id("demo", "tenant-a", "user-a", "thread-1")


class FakeStore:
    def __init__(self, *, fail: bool = False) -> None:
        self.answers: list[Answer] = []
        self.signals: list[Signal] = []
        self.fail = fail
        self._ids = itertools.count(1)

    async def add_answer(self, new: NewAnswer) -> Answer:
        if self.fail:
            raise RuntimeError("db down")
        key = new.key
        answer = Answer(
            answer_id=f"ans-{next(self._ids)}",
            conversation_key=new.conversation_key,
            client_thread_id=new.client_thread_id,
            agent=key.agent,
            tenant_id=key.tenant_id,
            user_id=key.user_id,
            actor_role=new.actor.role,
            graph_version=new.version.graph,
            prompt_version=new.version.prompt,
            trace_id=new.trace_id,
            turn_kind=new.turn_kind,
            question=new.question,
            answer=new.answer,
            tool_calls=new.tool_calls,
            outcome=new.outcome,
            created_at=datetime.now(UTC),
            entry=new.entry,
            timing=new.timing,
        )
        self.answers.append(answer)
        return answer

    async def add_signal(
        self, answer_id: str, kind: SignalKind, actor: Actor, *, subtype: str | None = None, note: str | None = None
    ) -> Signal:
        signal = Signal(
            signal_id=f"sig-{next(self._ids)}",
            answer_id=answer_id,
            kind=kind,
            subtype=subtype,
            source=SOURCE_OF_KIND[kind],
            actor_id=actor.user_id,
            actor_role=actor.role,
            note=note,
            created_at=datetime.now(UTC),
        )
        self.signals.append(signal)
        return signal

    async def get_answer(self, answer_id: str) -> Answer | None:
        return next((a for a in self.answers if a.answer_id == answer_id), None)

    async def answers_of(self, conversation_key: str) -> list[Answer]:
        return [a for a in self.answers if a.conversation_key == conversation_key]


def _ev(name: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"event": name, "data": json.dumps(data or {}, ensure_ascii=False)}


class FakeAgent:
    """照劇本吐事件；`emit` 給了就在中途送一個系統訊號（模擬節點）。"""

    def __init__(self, script: list[dict[str, Any]], *, emit: str | None = None, boom: bool = False) -> None:
        self.script = script
        self.emit = emit
        self.boom = boom
        self.calls: list[dict[str, Any]] = []

    async def astream_events(self, message: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls.append({"message": message, **kwargs})
        for i, ev in enumerate(self.script):
            if i == 1 and self.emit:
                emit_flywheel_signal(self.emit, note="節點覺得可疑")
            yield ev
        if self.boom:
            raise RuntimeError("graph failed")

    async def aresume_events(self, decision: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        for ev in self.script:
            yield ev

    async def pending_interrupts(self, thread_id: str) -> list[str]:
        return ["int-1"]


SCRIPT = [
    _ev("tool", {"name": "lookup", "status": "running"}),
    _ev("text", {"chunk": "你好"}),
    _ev("tool", {"name": "lookup", "status": "done", "count": 2}),
    _ev("text", {"chunk": "，世界"}),
    _ev("done"),
]


def _request(identity: dict[str, Any] | None = None) -> Request:
    scope = {"type": "http", "headers": [], "app": None}
    request = Request(scope)
    request.state.identity = identity or {"tenant_id": "tenant-a", "user_id": "user-a", "role": "member"}
    return request


def _verify(request: Request) -> dict[str, Any]:
    return dict(request.state.identity)


def _wrap(agent: Any, store: FakeStore, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "store": lambda r: store,
        "version": VERSION,
        "verify_token": _verify,
        "trace_id_of": lambda r: "trace-0001",
    }
    kwargs.update(overrides)
    return record_turns(lambda r: agent, **kwargs)


COMMON = {"thread_id": KEY, "binding_ref": "thread-1", "tenant_id": "tenant-a", "user_id": "user-a"}


async def _drain(source: AsyncIterator[dict[str, Any]]) -> list[dict[str, Any]]:
    return [ev async for ev in source]


async def test_turn_end_writes_answer_before_terminal_event() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent(SCRIPT), store)(_request())
    events = await _drain(agent.astream_events(message="打招呼", **COMMON))

    (answer,) = store.answers
    assert answer.conversation_key == KEY
    assert answer.client_thread_id == "thread-1"
    assert (answer.agent, answer.user_id, answer.actor_role) == ("demo", "user-a", "member")
    assert (answer.graph_version, answer.prompt_version, answer.trace_id) == ("graph-v1", "prompt-v1", "trace-0001")
    assert (answer.turn_kind, answer.question, answer.answer, answer.outcome) == (
        TurnKind.MESSAGE,
        "打招呼",
        "你好，世界",
        "done",
    )
    assert answer.tool_calls == ({"name": "lookup", "status": "done"},)

    names = [e["event"] for e in events]
    assert names[-2:] == [ANSWER_RECORDED_EVENT, "done"]
    assert json.loads(events[-2]["data"]) == {"answerId": answer.answer_id}


async def test_recorded_event_becomes_agui_custom_event() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent(SCRIPT), store)(_request())
    out = [
        json.loads(e.model_dump_json(by_alias=True, exclude_none=True))
        async for e in to_agui_events(agent.astream_events(message="hi", **COMMON), thread_id=KEY, run_id="r")
    ]
    custom = [e for e in out if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT]
    assert custom == [{"type": "CUSTOM", "name": ANSWER_RECORDED_EVENT, "value": {"answerId": "ans-1"}}]
    assert out[-1]["type"] == "RUN_FINISHED"


async def test_unwrapped_agent_writes_nothing() -> None:
    """拿掉掛點：一筆都不寫，也不會有任何錯誤。驗收 1 的反面。"""
    store = FakeStore()
    await _drain(FakeAgent(SCRIPT).astream_events(message="hi", **COMMON))
    assert store.answers == []


async def test_system_signal_from_node_is_linked_to_the_answer() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent(SCRIPT, emit="empty_result"), store)(_request())
    await _drain(agent.astream_events(message="hi", **COMMON))
    (answer,) = store.answers
    (signal,) = store.signals
    assert (signal.answer_id, signal.kind, signal.subtype, signal.note) == (
        answer.answer_id,
        SignalKind.SYSTEM,
        "empty_result",
        "節點覺得可疑",
    )
    assert signal.actor_role == "system"


async def test_interrupt_and_resume_turns() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent([_ev("interrupt", {"type": "card"})]), store)(_request())
    await _drain(agent.astream_events(message=None, **COMMON))
    await _drain(agent.aresume_events(decision={"confirmed": True}, **COMMON))
    assert [(a.turn_kind, a.outcome) for a in store.answers] == [
        (TurnKind.AGENT_INITIATED, "interrupt"),
        (TurnKind.RESUME, "interrupt"),
    ]
    assert store.answers[1].question == '{"confirmed": true}'
    assert await agent.pending_interrupts(KEY) == ["int-1"]  # 其他屬性轉給原 agent


async def test_stream_without_terminal_event_is_recorded_as_incomplete() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent([_ev("text", {"chunk": "半句"})]), store)(_request())
    events = await _drain(agent.astream_events(message="hi", **COMMON))
    assert store.answers[0].outcome == "incomplete"
    assert events[-1]["event"] == ANSWER_RECORDED_EVENT


async def test_cancelled_turn_is_recorded() -> None:
    """客戶端斷線：串流被關掉，已送出的部分也留紀錄。"""
    store = FakeStore()
    agent = _wrap(FakeAgent(SCRIPT), store)(_request())
    stream = agent.astream_events(message="hi", **COMMON)
    await stream.__anext__()
    await stream.__anext__()
    await stream.aclose()
    (answer,) = store.answers
    assert (answer.outcome, answer.answer) == ("cancelled", "你好")


async def test_user_id_with_colon_is_recorded() -> None:
    store = FakeStore()
    key = namespaced_thread_id("demo", "org:1", "provider:42", "thread-1")
    identity = {"tenant_id": "org:1", "user_id": "provider:42", "role": "member"}
    agent = _wrap(FakeAgent(SCRIPT), store)(_request(identity))
    await _drain(
        agent.astream_events(message="hi", thread_id=key, binding_ref="thread-1", tenant_id="org:1", user_id="provider:42")
    )
    (answer,) = store.answers
    assert (answer.tenant_id, answer.user_id) == ("org:1", "provider:42")


async def test_exception_is_recorded_and_reraised() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent([_ev("text", {"chunk": "x"})], boom=True), store)(_request())
    with pytest.raises(RuntimeError, match="graph failed"):
        await _drain(agent.astream_events(message="hi", **COMMON))
    assert store.answers[0].outcome == "error"


async def test_store_failure_does_not_break_the_turn() -> None:
    store = FakeStore(fail=True)
    agent = _wrap(FakeAgent(SCRIPT), store)(_request())
    events = await _drain(agent.astream_events(message="hi", **COMMON))
    assert [e["event"] for e in events] == [e["event"] for e in SCRIPT]


async def test_missing_role_skips_recording() -> None:
    store = FakeStore()
    agent = _wrap(FakeAgent(SCRIPT), store)(_request({"tenant_id": "tenant-a", "user_id": "user-a"}))
    events = await _drain(agent.astream_events(message="hi", **COMMON))
    assert store.answers == []
    assert [e["event"] for e in events] == [e["event"] for e in SCRIPT]


# ── 端點 ─────────────────────────────────────────────────────────────


def _app(store: FakeStore) -> FastAPI:
    app = FastAPI()

    def verify(request: Request) -> dict[str, Any]:
        user = request.headers.get("x-user", "user-a")
        return {"tenant_id": "tenant-a", "user_id": user, "role": "member"}

    app.include_router(build_record_router(store=lambda r: store, verify_token=verify, agent_ids=["demo"]), prefix="/agui")
    return app


async def _seed(store: FakeStore) -> Answer:
    agent = _wrap(FakeAgent(SCRIPT), store)(_request())
    await _drain(agent.astream_events(message="打招呼", **COMMON))
    return store.answers[-1]


async def test_feedback_on_own_answer() -> None:
    store = FakeStore()
    answer = await _seed(store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as client:
        resp = await client.post(
            "/agui/agent/demo/feedback", json={"answerId": answer.answer_id, "kind": "thumbs_down", "note": "答錯"}
        )
    assert resp.status_code == 200, resp.text
    (signal,) = store.signals
    assert (signal.answer_id, signal.kind, signal.actor_id, signal.actor_role, signal.note) == (
        answer.answer_id,
        SignalKind.THUMBS_DOWN,
        "user-a",
        "member",
        "答錯",
    )
    assert resp.json() == {"signalId": signal.signal_id}


@pytest.mark.parametrize(
    ("path", "body", "headers", "status"),
    [
        ("/agui/agent/demo/feedback", {"kind": "thumbs_down"}, {"x-user": "user-b"}, 404),  # 別人的回答
        ("/agui/agent/other/feedback", {"kind": "thumbs_down"}, {}, 404),  # 不認得的 agent
        ("/agui/agent/demo/feedback", {"kind": "system"}, {}, 422),  # 使用者不能送系統訊號
        ("/agui/agent/demo/feedback", {"kind": "thumbs_down", "note": "x" * 501}, {}, 422),
    ],
)
async def test_feedback_rejections(path: str, body: dict[str, Any], headers: dict[str, str], status: int) -> None:
    store = FakeStore()
    answer = await _seed(store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as client:
        resp = await client.post(path, json={"answerId": answer.answer_id, **body}, headers=headers)
    assert resp.status_code == status, resp.text
    assert store.signals == []


async def test_answers_endpoint_is_scoped_to_caller() -> None:
    store = FakeStore()
    answer = await _seed(store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as client:
        mine = await client.get("/agui/agent/demo/answers", params={"threadId": "thread-1"})
        theirs = await client.get("/agui/agent/demo/answers", params={"threadId": "thread-1"}, headers={"x-user": "user-b"})
    assert [a["answerId"] for a in mine.json()["answers"]] == [answer.answer_id]
    assert theirs.json()["answers"] == []

# ── 耗時摘要與入口 ──────────────────────────────────────────────────
#
# 對照單子驗收：
# 1. 兩節點、其中一個有模型呼叫的假 agent 跑一輪：摘要兩項、順序對、token 等於假模型給的值、入口等於注入的值
# 2. 子圖裡的模型呼叫歸到明確的子圖節點名（`外層/內層`），不是遺失
# 3. 收集丟例外時，回答照寫、摘要為空

IN_TOKENS, OUT_TOKENS = 13, 5


class _UsageModel(BaseChatModel):
    """固定回一句、帶固定 token 用量的假模型。不串流，用量才不會在切塊時掉。"""

    @property
    def _llm_type(self) -> str:
        return "fake-usage"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        msg = AIMessage(
            content="ok",
            usage_metadata={"input_tokens": IN_TOKENS, "output_tokens": OUT_TOKENS, "total_tokens": IN_TOKENS + OUT_TOKENS},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


class _S(TypedDict):
    log: Annotated[list[str], operator.add]


async def _plain(state: _S) -> dict[str, Any]:
    return {"log": ["plain"]}


async def _think(state: _S) -> dict[str, Any]:
    await _UsageModel().ainvoke("q")
    return {"log": ["think"]}


def _two_nodes() -> Any:
    b = StateGraph(_S)
    b.add_node("fetch", _plain)
    b.add_node("think", _think)
    b.add_edge(START, "fetch")
    b.add_edge("fetch", "think")
    b.add_edge("think", END)
    return b.compile()


def _with_subgraph() -> Any:
    inner = StateGraph(_S)
    inner.add_node("draft", _think)
    inner.add_edge(START, "draft")
    inner.add_edge("draft", END)
    outer = StateGraph(_S)
    outer.add_node("route", _plain)
    outer.add_node("flow", inner.compile())
    outer.add_edge(START, "route")
    outer.add_edge("route", "flow")
    outer.add_edge("flow", END)
    return outer.compile()


class GraphAgent:
    """把 graph 包成 `ChatAgent` 的形狀：照 `callbacks` 跑 graph，最後送 text 與 done。"""

    def __init__(self, graph: Any) -> None:
        self.graph = graph

    async def astream_events(self, message: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        config = {"callbacks": list(kwargs.get("callbacks") or [])}
        async for _ in self.graph.astream_events({"log": []}, config=config, version="v2"):
            pass
        yield {"event": "text", "data": json.dumps({"chunk": "完成"})}
        yield {"event": "done", "data": "{}"}

    async def aresume_events(self, decision: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "done", "data": "{}"}


async def _run(graph: Any, store: FakeStore, **overrides: Any) -> None:
    agent = _wrap(GraphAgent(graph), store, **overrides)(_request())
    async for _ in agent.astream_events(message="問", **COMMON, callbacks=[]):
        pass


async def test_two_nodes_sequence_tokens_and_entry() -> None:
    """驗收 1。會紅：摘要空、順序錯、token 歸到別的節點、入口沒寫。"""
    store = FakeStore()
    await _run(_two_nodes(), store, entry_of=lambda r: "playground")

    (answer,) = store.answers
    assert answer.entry == "playground"
    timing = answer.timing
    assert isinstance(timing, TurnTiming)
    assert [n.node for n in timing.nodes] == ["fetch", "think"]
    fetch, think = timing.nodes
    assert (fetch.model_calls, fetch.input_tokens, fetch.output_tokens) == (0, 0, 0)
    assert (think.model_calls, think.input_tokens, think.output_tokens) == (1, IN_TOKENS, OUT_TOKENS)
    assert timing.total_ms >= max(fetch.duration_ms, think.duration_ms) >= 0


async def test_entry_is_empty_when_not_injected() -> None:
    store = FakeStore()
    await _run(_two_nodes(), store)
    assert store.answers[0].entry is None


async def test_subgraph_model_call_lands_on_inner_node() -> None:
    """驗收 2。會紅：子圖案例 token 為 0（歸不到節點）。"""
    store = FakeStore()
    await _run(_with_subgraph(), store)

    timing = store.answers[0].timing
    assert timing is not None
    assert [n.node for n in timing.nodes] == ["route", "flow/draft"]
    draft = timing.nodes[1]
    assert (draft.model_calls, draft.input_tokens, draft.output_tokens) == (1, IN_TOKENS, OUT_TOKENS)


async def test_same_node_twice_is_two_entries() -> None:
    b = StateGraph(_S)
    b.add_node("think", _think)
    b.add_edge(START, "think")
    b.add_conditional_edges("think", lambda s: END if len(s["log"]) >= 2 else "think")
    collector = TurnTimingCollector()
    await b.compile().ainvoke({"log": []}, config={"callbacks": [collector]})
    timing = collector.summary()
    assert timing is not None
    assert [n.node for n in timing.nodes] == ["think", "think"]
    assert all(n.input_tokens == IN_TOKENS for n in timing.nodes)


async def test_existing_callbacks_still_receive_events() -> None:
    """收集器接在原本的 callbacks 後面，不取代它們；router 共用的那份 list 不被改到。"""

    class Seen(BaseCallbackHandler):
        def __init__(self) -> None:
            self.count = 0

        def on_chain_start(self, *a: Any, **kw: Any) -> None:
            self.count += 1

    seen = Seen()
    shared = [seen]
    store = FakeStore()
    agent = _wrap(GraphAgent(_two_nodes()), store)(_request())
    async for _ in agent.astream_events(message="問", **COMMON, callbacks=shared):
        pass
    assert seen.count > 0
    assert shared == [seen]
    assert store.answers[0].timing is not None


async def test_collector_failure_mid_run_keeps_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """驗收 3（收集途中丟例外）。會紅：那一輪沒寫回答或回應失敗。"""

    def boom(self: TurnTimingCollector, run_id: Any) -> Any:
        raise RuntimeError("collector broke")

    monkeypatch.setattr(TurnTimingCollector, "_nearest_node", boom)
    store = FakeStore()
    await _run(_two_nodes(), store, entry_of=lambda r: "web")

    (answer,) = store.answers
    assert (answer.answer, answer.outcome, answer.entry) == ("完成", "done", "web")
    assert answer.timing is None


async def test_summary_failure_keeps_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """驗收 3（算摘要丟例外）。"""

    def boom(self: TurnTimingCollector) -> Any:
        raise RuntimeError("summary broke")

    monkeypatch.setattr(TurnTimingCollector, "summary", boom)
    store = FakeStore()
    await _run(_two_nodes(), store)

    (answer,) = store.answers
    assert answer.outcome == "done"
    assert answer.timing is None


async def test_entry_of_failure_keeps_answer() -> None:
    def boom(request: Any) -> str:
        raise RuntimeError("no entry")

    store = FakeStore()
    await _run(_two_nodes(), store, entry_of=boom)
    (answer,) = store.answers
    assert answer.entry is None
    assert answer.timing is not None


def test_usage_falls_back_to_llm_output() -> None:
    result = LLMResult(generations=[[]], llm_output={"token_usage": {"prompt_tokens": 7, "completion_tokens": 3}})
    assert _usage(result) == (7, 3)


class _StreamingUsageModel(_UsageModel):
    """串流的假模型：用量放在最後一塊，像多數供應商串流時那樣。"""

    async def _astream(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> Any:
        yield ChatGenerationChunk(message=AIMessageChunk(content="o"))
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="k",
                usage_metadata={"input_tokens": IN_TOKENS, "output_tokens": OUT_TOKENS, "total_tokens": IN_TOKENS + OUT_TOKENS},
            )
        )


async def _chain_node(state: _S) -> dict[str, Any]:
    # 模型包在 prompt | model 裡：模型 run 的父 run 是 RunnableSequence，不是節點，要往上找
    chain = ChatPromptTemplate.from_messages([("human", "{q}")]) | _StreamingUsageModel()
    await chain.ainvoke({"q": "問"})
    return {"log": ["chain"]}


async def test_model_inside_chain_and_streaming_is_attributed() -> None:
    """模型不是節點的直接子 run（包在 chain 裡）、而且串流：token 仍歸到那個節點。

    會紅：只認直接父 run 時 model_calls 與 token 為 0。
    """
    b = StateGraph(_S)
    b.add_node("compose", _chain_node)
    b.add_edge(START, "compose")
    b.add_edge("compose", END)
    store = FakeStore()
    await _run(b.compile(), store)
    timing = store.answers[0].timing
    assert timing is not None
    (node,) = timing.nodes
    assert (node.node, node.model_calls, node.input_tokens, node.output_tokens) == ("compose", 1, IN_TOKENS, OUT_TOKENS)
