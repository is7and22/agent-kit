"""上下文管理分兩層：外層的對話摘要與整段上限、子圖內只改送出內容的裁剪。對照單子驗收 1–4。

假模型記下每次呼叫收到的訊息，驗「送給模型的內容」；存起來的對話從 checkpoint 讀，驗「存的資料」。
"""
from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain.agents.middleware import (
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    ModelCallLimitMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from dev.chat.agui import build_copilot_router
from dev.chat.core import RecordingConfig
from dev.chat.declare import Effect, domain_tool
from dev.chat.flow_builders import build_react_subgraph
from dev.chat.history import ThreadHistoryReader
from dev.chat.intent_router import IntentRouter
from dev.chat.react_loop import CONTEXT_TRIMMED, LIMIT_REACHED, THREAD_LIMIT_REACHED, sent_context_trimmed
from dev.chat.state import ChatState
from dev.chat.thread_context import TURN_LIMIT_NODE, ThreadContext, ThreadTurnLimit, is_summary
from dev.chat.turn_timing import TurnTimingCollector
from dev.manifest import EFFECT_LABELS, LabelFile, build_manifest, domain_lines, step_from_event, validate_manifest
from dev.manifest.flowread import flow_structure, node_ids, route_names
from dev.manifest.framework import ROUTE_LABELS, is_middleware_node
from dev.record import Actor, AgentVersion, Answer, NewAnswer, Signal, SignalKind
from dev.record.model import SOURCE_OF_KIND

AGENT_ID = "demo"
PLACEHOLDER = "[已清除]"
LIMIT_REPLY = "這段對話太長了，請開新的對話"


class Recording(BaseChatModel):
    """照清單回，清單用完回「答 n」；`seen` 記每次呼叫收到的訊息。"""

    responses: list[AIMessage] = []
    seen: list[list[BaseMessage]] = []
    i: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-recording"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self

    def _next(self, messages: list[BaseMessage]) -> AIMessage:
        self.seen.append(list(messages))
        msg = self.responses[self.i] if self.i < len(self.responses) else AIMessage(content=_answer(self.i))
        self.i += 1
        return msg

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])

    def _stream(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any
    ) -> Iterator[ChatGenerationChunk]:
        """AG-UI 的回答從串流的 token 收：文字一次送出、工具呼叫一次送出。"""
        msg = self._next(messages)
        if msg.tool_calls:
            chunks = [
                {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": n}
                for n, c in enumerate(msg.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=chunks))
            return
        chunk = ChatGenerationChunk(message=AIMessageChunk(content=str(msg.content)))
        if run_manager is not None:
            run_manager.on_llm_new_token(str(msg.content), chunk=chunk)
        yield chunk


def _answer(n: int) -> str:
    return f"答 {n}：" + "這是一段夠長的回答內容。" * 10


def _question(n: int) -> str:
    return f"第 {n} 個問題：" + "這是一段夠長的提問內容。" * 10


def _model(responses: list[AIMessage] | None = None) -> Recording:
    return Recording(responses=list(responses or []), seen=[])


def _summarizer() -> GenericFakeChatModel:
    return GenericFakeChatModel(messages=itertools.repeat(AIMessage(content="前文摘要")))


def _summarization() -> SummarizationMiddleware:
    return SummarizationMiddleware(model=_summarizer(), trigger=("messages", 6), keep=("messages", 2))


def _lookup(calls: list[str]) -> BaseTool:
    @domain_tool(effect=Effect.READ)
    def lookup(q: str) -> str:
        """查一筆假資料。"""
        calls.append(q)
        return f"假資料原文 {q}"

    return lookup


def _call(n: int) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "lookup", "args": {"q": f"x{n}"}, "id": f"call-{n}"}])


def _sent(messages: list[BaseMessage]) -> list[BaseMessage]:
    return [m for m in messages if not isinstance(m, SystemMessage)]


async def _stored(agent: IntentRouter, thread: str) -> list[Any]:
    state = await agent.get_compiled_graph().aget_state({"configurable": {"thread_id": thread}})
    return list(state.values["messages"])


# ── 驗收 1：外層摘要讓前文真的變短 ────────────────────────────────────


async def _six_turns(context: ThreadContext | None) -> tuple[Recording, IntentRouter]:
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[_lookup([])], system_prompt="s")
    agent = IntentRouter(
        flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(), thread_context=context
    )
    for n in range(1, 7):
        await agent.chat(thread_id="t", message=_question(n))
    return model, agent


async def test_outer_summary_makes_the_sixth_turn_shorter_and_is_stored() -> None:
    plain, _ = await _six_turns(None)
    summarized, agent = await _six_turns(ThreadContext(summarization=_summarization()))

    without, with_ = _sent(plain.seen[5]), _sent(summarized.seen[5])
    assert len(with_) < len(without), (len(with_), len(without))
    assert sum(len(str(m.content)) for m in with_) < sum(len(str(m.content)) for m in without)
    assert any(is_summary(m) and "前文摘要" in str(m.content) for m in with_), "第 6 輪要收到摘要那一則"
    # 這一輪剛問的題沒被摘掉：最後一則就是它
    assert with_[-1].content == _question(6)

    stored = await _stored(agent, "t")
    assert is_summary(stored[0]), "存起來的外層對話要是摘要後的形狀"
    assert len(stored) < 12
    assert [m.content for m in stored[-2:]] == [_question(6), _answer(5)]


async def test_summary_never_swallows_the_question_of_this_turn() -> None:
    """keep 用 tokens 設到最小：全部丟給摘要的話剛問的題也會被摘掉。切在這一輪開頭才保得住。"""
    summarizer_inputs: list[str] = []

    class Spy(GenericFakeChatModel):
        async def ainvoke(self, input: Any, *a: Any, **kw: Any) -> Any:  # noqa: A002
            summarizer_inputs.append(str(input))
            return await super().ainvoke(input, *a, **kw)

    summary = SummarizationMiddleware(
        model=Spy(messages=itertools.repeat(AIMessage(content="摘要"))), trigger=("messages", 2), keep=("tokens", 1)
    )
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(),
                         thread_context=ThreadContext(summarization=summary))
    await agent.chat(thread_id="t", message="舊問題")
    await agent.chat(thread_id="t", message="剛問的題")
    assert _sent(model.seen[-1])[-1].content == "剛問的題"
    assert summarizer_inputs and not any("剛問的題" in s for s in summarizer_inputs)


async def test_summary_effect_shows_once_and_not_when_it_did_nothing() -> None:
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(),
                         thread_context=ThreadContext(summarization=_summarization()))
    effects: list[list[str | None]] = []
    for n in range(1, 6):
        timing = TurnTimingCollector()
        await agent.chat(thread_id="t", message=f"問 {n}", callbacks=[timing])
        summary = timing.summary()
        assert summary is not None
        effects.append([x.effect for x in summary.nodes if x.node == "SummarizationMiddleware.before_agent"])
    # 第 4 輪前文到 6 則才摘要；其他輪節點有跑、沒有結果
    assert effects == [[None], [None], [None], [CONTEXT_TRIMMED], [None]]


async def test_history_reader_does_not_show_the_summary_as_a_user_message() -> None:
    saver = MemorySaver()
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=saver,
                         thread_context=ThreadContext(summarization=_summarization()))
    for n in range(1, 5):
        await agent.chat(thread_id="t", message=f"問 {n}")
    history = await ThreadHistoryReader(saver).read("t")
    assert not any("summary" in m["content"].lower() or "前文摘要" in m["content"] for m in history["messages"])
    assert history["messages"][-2]["content"] == "問 4"


# ── 驗收 2：整段對話上限存在外層，跨輪保留 ────────────────────────────


class FakeStore:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self._ids = itertools.count(1)

    async def add_answer(self, new: NewAnswer) -> Answer:
        key = new.key
        answer = Answer(
            answer_id=f"ans-{next(self._ids)}", conversation_key=new.conversation_key,
            client_thread_id=new.client_thread_id, agent=key.agent, tenant_id=key.tenant_id, user_id=key.user_id,
            actor_role=new.actor.role, graph_version=new.version.graph, prompt_version=new.version.prompt,
            trace_id=new.trace_id, turn_kind=new.turn_kind, question=new.question, answer=new.answer,
            tool_calls=new.tool_calls, outcome=new.outcome, created_at=datetime.now(UTC), entry=new.entry,
            timing=new.timing, manifest_version=new.manifest_version,
        )
        self.answers.append(answer)
        return answer

    async def add_signal(
        self, answer_id: str, kind: SignalKind, actor: Actor, *, subtype: str | None = None, note: str | None = None
    ) -> Signal:
        return Signal(
            signal_id=f"sig-{next(self._ids)}", answer_id=answer_id, kind=kind, subtype=subtype,
            source=SOURCE_OF_KIND[kind], actor_id=actor.user_id, actor_role=actor.role, note=note,
            created_at=datetime.now(UTC),
        )


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": "user-a", "user_token": "fake-token", "role": "member"}


def _labels(agent: IntentRouter) -> LabelFile:
    structure = flow_structure(agent.get_compiled_graph())
    assert structure is not None
    return LabelFile(
        nodes={i: {"label": i, "domain": None} for i in node_ids(structure) if not is_middleware_node(i)},
        routes={r: {"label": r} for r in route_names(structure) if r not in ROUTE_LABELS},
        tools={"lookup": {"label": "查資料", "target": "q"}},
    )


async def _turns_over_agui(agent: IntentRouter, questions: list[str]) -> tuple[list[list[dict[str, Any]]], Any, FakeStore]:
    store = FakeStore()
    manifest = build_manifest(agent, labels=_labels(agent), id=AGENT_ID, name="示範")
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent, verify_token=_verify, agent_id=AGENT_ID, manifest=manifest,
            recording=RecordingConfig(
                store=lambda r: store, version=AgentVersion(graph="g", prompt="p"), trace_id_of=lambda r: None
            ),
        ),
        prefix="/agui",
    )
    runs: list[list[dict[str, Any]]] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for n, q in enumerate(questions, start=1):
            body = {"threadId": "thread-1", "runId": f"run-{n}",
                    "messages": [{"id": f"m{n}", "role": "user", "content": q}]}
            resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
            assert resp.status_code == 200
            runs.append([json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")])
    return runs, manifest, store


async def test_thread_turn_limit_hits_on_the_fourth_turn_and_says_which_limit() -> None:
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[_lookup([])], system_prompt="s")
    context = ThreadContext(turn_limit=ThreadTurnLimit(max_turns=3, reply=LIMIT_REPLY))
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(),
                         thread_context=context)

    runs, manifest, store = await _turns_over_agui(agent, ["一", "二", "三", "四"])

    assert model.i == 3, "第 4 輪不進子圖、不呼叫模型"
    fourth = runs[3]
    assert "RUN_ERROR" not in [e["type"] for e in fourth]
    sent = "".join(e["delta"] for e in fourth if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert sent == LIMIT_REPLY
    finished = next(e for e in fourth if e["type"] == "RUN_FINISHED")
    assert finished["result"]["outcome"] == LIMIT_REACHED
    steps = [e for e in fourth if e["type"] == "STEP_FINISHED"]
    # 看得出是整段上限：結果種類跟單輪上限分開，落在整段上限的節點
    assert [(e["stepName"], e["metadata"]["effect"]) for e in steps if e["metadata"].get("effect")] == [
        (TURN_LIMIT_NODE, THREAD_LIMIT_REACHED)
    ]
    assert [a.outcome for a in store.answers] == ["done", "done", "done", LIMIT_REACHED]
    timing = store.answers[3].timing
    assert timing is not None
    assert [(n.node, n.effect) for n in timing.nodes if n.effect] == [(TURN_LIMIT_NODE, THREAD_LIMIT_REACHED)]
    # 前 3 輪節點有跑、沒有結果
    for run in runs[:3]:
        assert not [e for e in run if e["type"] == "STEP_FINISHED" and e["metadata"].get("effect")]
    lines = domain_lines(manifest, [step_from_event(e["stepName"], e["metadata"]) for e in steps])
    assert lines.count(EFFECT_LABELS[THREAD_LIMIT_REACHED]) == 1
    assert EFFECT_LABELS[THREAD_LIMIT_REACHED] != EFFECT_LABELS[LIMIT_REACHED]
    assert EFFECT_LABELS[LIMIT_REACHED] not in lines
    assert not any("ThreadTurnLimit" in line for line in lines), lines
    validate_manifest(manifest.to_json())


async def test_thread_turn_limit_keeps_replying_after_it_is_hit() -> None:
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(),
                         thread_context=ThreadContext(turn_limit=ThreadTurnLimit(max_turns=1, reply=LIMIT_REPLY)))
    replies = [await agent.chat(thread_id="t", message=q) for q in ("一", "二", "三")]
    assert replies == [_answer(0), LIMIT_REPLY, LIMIT_REPLY]
    # 別的 thread 從 0 算
    assert await agent.chat(thread_id="other", message="一") == _answer(1)


class Plain(TypedDict):
    messages: Annotated[list, add_messages]


async def test_runs_without_a_user_message_are_not_counted() -> None:
    """進頁開場 3 次再問 3 題：上限 3 時第 3 題照答，第 4 題才撞。"""
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver(),
                         entry_flow="react",
                         thread_context=ThreadContext(turn_limit=ThreadTurnLimit(max_turns=3, reply=LIMIT_REPLY)))

    async def open_page() -> None:
        async for _ in agent.astream_events(thread_id="t", message=None):
            pass

    for _ in range(3):
        await open_page()
    replies = [await agent.chat(thread_id="t", message=q) for q in ("一", "二", "三", "四")]
    assert replies[:3] == [_answer(3), _answer(4), _answer(5)]
    assert replies[3] == LIMIT_REPLY
    # 撞到之後進頁開場不計數、也不擋
    await open_page()
    assert model.i == 7
    graph = agent.get_compiled_graph()
    state = await graph.aget_state({"configurable": {"thread_id": "t"}})
    assert state.values["thread_turns"] == 3


async def test_client_tool_result_run_is_not_counted() -> None:
    """前端工具帶結果回來的 run 不是提問：不計數。"""
    seen: list[int] = []

    async def flow(state: ChatState) -> dict[str, Any]:
        seen.append(len(state["messages"]))
        return {"messages": [AIMessage(content="好")]}

    builder = StateGraph(ChatState)
    builder.add_node("flow", flow)
    builder.add_edge("flow", END)
    limit = ThreadContext(turn_limit=ThreadTurnLimit(max_turns=1, reply=LIMIT_REPLY))
    builder.add_edge(START, limit.add_to(builder, then="flow"))
    graph = builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    await graph.ainvoke({"messages": [HumanMessage(content="問")]}, config)
    out = await graph.ainvoke({"messages": [ToolMessage(content="前端做完了", tool_call_id="nav-1")]}, config)
    assert out["messages"][-1].content == "好" and out["thread_turns"] == 1
    out = await graph.ainvoke({"messages": [HumanMessage(content="再問")]}, config)
    assert out["messages"][-1].content == LIMIT_REPLY


def test_turn_limit_needs_the_counter_in_the_outer_state() -> None:
    builder = StateGraph(Plain)
    builder.add_node("x", lambda s: {})
    with pytest.raises(ValueError, match="thread_turns"):
        ThreadContext(turn_limit=ThreadTurnLimit(max_turns=1, reply="r")).add_to(builder, then="x")


@pytest.mark.parametrize("kwargs", [{"max_turns": 0, "reply": "r"}, {"max_turns": 2, "reply": "  "}])
def test_turn_limit_has_no_defaults_and_checks_its_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ThreadTurnLimit(**kwargs)


async def test_context_hook_works_on_a_self_built_outer_graph() -> None:
    """自組的外層圖：`add_to` 回入口節點，呼叫端自己接 START。"""
    model = _model()
    flow = build_react_subgraph(llm=model, tools=[], system_prompt="s")
    builder = StateGraph(ChatState)
    builder.add_node("react", flow)
    builder.add_edge("react", END)
    context = ThreadContext(
        summarization=_summarization(), turn_limit=ThreadTurnLimit(max_turns=5, reply=LIMIT_REPLY)
    )
    entry = context.add_to(builder, then="react")
    assert entry == TURN_LIMIT_NODE
    builder.add_edge(START, entry)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    for n in range(1, 7):
        out = await graph.ainvoke({"messages": [HumanMessage(content=f"問 {n}")]}, config)
    assert out["messages"][-1].content == LIMIT_REPLY
    assert out["thread_turns"] == 5
    assert any(is_summary(m) for m in out["messages"])


# ── 驗收 3：子圖只改送出的內容 ────────────────────────────────────────


async def test_request_only_trimming_in_the_subgraph_keeps_the_stored_originals() -> None:
    calls: list[str] = []
    model = _model([*(_call(n) for n in range(1, 7)), AIMessage(content="六份都讀完了")])
    trim = ContextEditingMiddleware(edits=[ClearToolUsesEdit(trigger=1, keep=1, placeholder=PLACEHOLDER)])
    flow = build_react_subgraph(llm=model, tools=[_lookup(calls)], system_prompt="s", middleware=[trim])
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver())

    runs, manifest, store = await _turns_over_agui(agent, ["讀六份資料"])

    assert calls == [f"x{n}" for n in range(1, 7)] and model.i == 7
    # 第 7 次模型呼叫：舊的工具結果是替換字樣，最新一則保留
    tool_results = [m for m in model.seen[6] if isinstance(m, ToolMessage)]
    assert [m.content for m in tool_results[:-1]] == [PLACEHOLDER] * 5
    assert tool_results[-1].content == "假資料原文 x6"
    # checkpoint 裡是原文
    # AG-UI 的 thread id 加了命名空間：直接讀 checkpointer 最新的那份
    saver = agent.get_compiled_graph().checkpointer
    latest = await anext(aiter(saver.alist(None, limit=1)))
    stored = [m.content for m in latest.checkpoint["channel_values"]["messages"] if isinstance(m, ToolMessage)]
    assert stored == [f"假資料原文 x{n}" for n in range(1, 7)]
    assert PLACEHOLDER not in json.dumps(stored, ensure_ascii=False)
    # answers 是原文：回答與六次工具呼叫
    [answer] = store.answers
    assert answer.answer == "六份都讀完了" and answer.outcome == "done"
    assert [c["name"] for c in answer.tool_calls] == ["lookup"] * 6
    # 裁剪起作用：記在模型節點；領域層出現「前文太長，已精簡」
    steps = [e for e in runs[0] if e["type"] == "STEP_FINISHED"]
    trimmed = [e["stepName"] for e in steps if e["metadata"].get("effect") == CONTEXT_TRIMMED]
    assert trimmed and all(s == "react/model" for s in trimmed)
    assert answer.timing is not None and any(n.effect == CONTEXT_TRIMMED for n in answer.timing.nodes)
    lines = domain_lines(manifest, [step_from_event(e["stepName"], e["metadata"]) for e in steps])
    assert lines.count(EFFECT_LABELS[CONTEXT_TRIMMED]) == 1, "同一輪只出一句"
    model_label = "react:model"
    assert lines.count(model_label) == 7, "模型節點的標籤不被結果蓋掉"
    assert lines[lines.index(EFFECT_LABELS[CONTEXT_TRIMMED]) - 1] == model_label


async def test_summary_keeps_the_question_when_a_client_tool_result_comes_back() -> None:
    """前端工具帶結果回來的那一輪：這一輪是 [剛問的題, AI(工具呼叫), 工具結果]，剛問的題不得被摘掉。"""
    summarizer_inputs: list[str] = []

    class Spy(GenericFakeChatModel):
        async def ainvoke(self, input: Any, *a: Any, **kw: Any) -> Any:  # noqa: A002
            summarizer_inputs.append(str(input))
            return await super().ainvoke(input, *a, **kw)

    summary = SummarizationMiddleware(
        model=Spy(messages=itertools.repeat(AIMessage(content="摘要"))), trigger=("messages", 2), keep=("messages", 2)
    )
    seen: list[list[BaseMessage]] = []

    async def flow(state: ChatState) -> dict[str, Any]:
        seen.append(list(state["messages"]))
        return {"messages": [AIMessage(content="好")]}

    builder = StateGraph(ChatState)
    builder.add_node("flow", flow)
    builder.add_edge("flow", END)
    builder.add_edge(START, ThreadContext(summarization=summary).add_to(builder, then="flow"))
    graph = builder.compile(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    for n in range(1, 4):
        await graph.ainvoke({"messages": [HumanMessage(content=f"舊問題 {n}")]}, config)
    asking = AIMessage(content="", tool_calls=[{"name": "nav", "args": {}, "id": "nav-1"}])
    await graph.ainvoke({"messages": [HumanMessage(content="剛問的題"), asking]}, config)
    summarizer_inputs.clear()
    await graph.ainvoke({"messages": [ToolMessage(content="前端做完了", tool_call_id="nav-1")]}, config)
    contents = [str(m.content) for m in seen[-1]]
    assert "剛問的題" in contents and contents[-1] == "前端做完了"
    assert summarizer_inputs and not any("剛問的題" in x for x in summarizer_inputs)


async def test_no_trimming_effect_when_nothing_was_cut() -> None:
    model = _model([_call(1), AIMessage(content="答")])
    trim = ContextEditingMiddleware(edits=[ClearToolUsesEdit(trigger=10**9, placeholder=PLACEHOLDER)])
    flow = build_react_subgraph(llm=model, tools=[_lookup([])], system_prompt="s", middleware=[trim])
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver())
    timing = TurnTimingCollector()
    assert await agent.chat(thread_id="t", message="嗨", callbacks=[timing]) == "答"
    summary = timing.summary()
    assert summary is not None and not any(n.effect for n in summary.nodes)


def test_trim_detection_ignores_added_messages_and_catches_replaced_ones() -> None:
    a, b = HumanMessage(content="a", id="1"), ToolMessage(content="原文", tool_call_id="c", id="2")
    assert not sent_context_trimmed([a, b], [a, b])
    assert not sent_context_trimmed([HumanMessage(content="注入", id="9"), a, b], [a, b])
    assert sent_context_trimmed([a, b.model_copy(update={"content": PLACEHOLDER})], [a, b])
    assert sent_context_trimmed([b], [a, b])


# ── 驗收 4：子圖裡會改 state 的仍在建構時擋，訊息指向外層 ──────────────


@pytest.mark.parametrize("bad", [
    SummarizationMiddleware(model=GenericFakeChatModel(messages=iter([])), trigger=("messages", 5)),
    ModelCallLimitMiddleware(thread_limit=3),
    ToolCallLimitMiddleware(thread_limit=3),
])
def test_state_changing_context_middleware_is_refused_and_points_outward(bad: Any) -> None:
    with pytest.raises(ValueError, match="ThreadContext") as err:
        build_react_subgraph(llm=_model(), tools=[], system_prompt="s", middleware=[bad])
    assert "thread_context=" in str(err.value)
