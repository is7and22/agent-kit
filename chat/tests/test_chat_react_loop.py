"""迴圈層改用 create_agent：上限 middleware、領域層資料、kit middleware 的保證。對照單子驗收 2–4。

假模型會真的串流（逐字產生 `on_chat_model_stream`）：不串流的假模型驗不到「原文 token 沒送出」。
上限用 LangChain 的 `ModelCallLimitMiddleware(run_limit=2)`：模型連續要工具，第 3 次帶工具的呼叫前
停下，kit 用已有的結果做一次不綁工具的收尾呼叫。
"""
from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
)
from langchain.agents.middleware.types import hook_config
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver

from dev.chat.agui import build_copilot_router
from dev.chat.core import RecordingConfig
from dev.chat.declare import Effect, domain_tool
from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter
from dev.chat.open_exit import build_react_open_exit
from dev.chat.react_loop import CONTEXT_TRIMMED, LIMIT_REACHED, THREAD_LIMIT_REACHED, TOOL_LIMITED, ChatAgentState
from dev.chat.state import ChatState
from dev.chat.turn_timing import TurnTimingCollector
from dev.manifest import EFFECT_LABELS, LabelFile, build_manifest, domain_lines, step_from_event, validate_manifest
from dev.manifest.flowread import flow_structure, node_ids, route_names
from dev.manifest.framework import ROUTE_LABELS, is_middleware_node
from dev.record import Actor, AgentVersion, Answer, NewAnswer, Signal, SignalKind
from dev.record.model import SOURCE_OF_KIND

RAW = "查到了，原文含機密"
REWRITTEN = "查到了，原文含＊＊"
LIMIT_LINE = EFFECT_LABELS[LIMIT_REACHED]
AGENT_ID = "demo"


class StreamingFake(BaseChatModel):
    """照清單回；串流時文字逐字送出、工具呼叫一次送出。`seen_tools`：每次呼叫時綁了幾個工具。"""

    responses: list[AIMessage]
    i: int = 0
    bound: int = 0
    seen_tools: list[int] = []

    @property
    def _llm_type(self) -> str:
        return "fake-streaming"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return _Bound(self, len(list(tools)))

    def _next(self) -> AIMessage:
        msg = self.responses[self.i]
        self.i += 1
        self.seen_tools.append(self.bound)
        self.bound = 0
        return msg

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next())])

    def _stream(
        self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any
    ) -> Iterator[ChatGenerationChunk]:
        msg = self._next()
        if msg.tool_calls:
            chunks = [
                {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": n}
                for n, c in enumerate(msg.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=chunks))
            return
        for ch in str(msg.content):
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=ch))
            if run_manager is not None:
                run_manager.on_llm_new_token(ch, chunk=chunk)
            yield chunk


class _Bound:
    """`bind_tools` 的結果：記下綁了幾個工具再交給假模型（收尾呼叫不經這裡，綁 0 個）。"""

    def __init__(self, model: StreamingFake, n: int) -> None:
        self.model, self.n = model, n

    def __getattr__(self, name: str) -> Any:
        return getattr(self.model, name)

    async def ainvoke(self, messages: Any, config: Any = None, **kw: Any) -> Any:
        self.model.bound = self.n
        return await self.model.ainvoke(messages, config, **kw)

    async def astream(self, messages: Any, config: Any = None, **kw: Any) -> Any:
        self.model.bound = self.n
        async for chunk in self.model.astream(messages, config, **kw):
            yield chunk


def _call(n: int) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "lookup", "args": {"q": f"x{n}"}, "id": f"call-{n}"}])


def _lookup(calls: list[str]) -> BaseTool:
    @domain_tool(effect=Effect.READ)
    def lookup(q: str) -> str:
        """查一筆假資料。"""
        calls.append(q)
        return "假資料"

    return lookup


async def redact(state: ChatState) -> dict[str, Any]:
    last = state["messages"][-1]
    return {"messages": [AIMessage(id=last.id, content=str(last.content).replace("機密", "＊＊"))]}


def _limited_exit(calls: list[str], model: StreamingFake) -> Any:
    return build_react_open_exit(
        llm=model,
        tools=[_lookup(calls)],
        system_prompt="只用唯讀工具回答",
        after=[("redact", redact)],
        middleware=[ModelCallLimitMiddleware(run_limit=2)],
    )


def _greedy() -> StreamingFake:
    """一直要工具；第 3 次（收尾）回答原文。"""
    return StreamingFake(responses=[_call(1), _call(2), AIMessage(content=RAW), _call(9)])


def _labels(agent: IntentRouter) -> LabelFile:
    """只宣告項目自己的節點與路由：框架的 middleware 節點與 create_agent 的路由不宣告也要過。"""
    structure = flow_structure(agent.get_compiled_graph())
    assert structure is not None
    return LabelFile(
        nodes={i: {"label": i, "domain": None} for i in node_ids(structure) if not is_middleware_node(i)},
        routes={r: {"label": r} for r in route_names(structure) if r not in ROUTE_LABELS},
        tools={"lookup": {"label": "查資料", "target": "q"}},
    )


# ── 驗收 2：上限 middleware ──────────────────────────────────────────


class FakeStore:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self._ids = itertools.count(1)

    async def add_answer(self, new: NewAnswer) -> Answer:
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
            manifest_version=new.manifest_version,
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


async def _run_over_agui(agent: IntentRouter, store: FakeStore) -> tuple[list[dict[str, Any]], Any]:
    manifest = build_manifest(agent, labels=_labels(agent), id=AGENT_ID, name="示範")
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            manifest=manifest,
            recording=RecordingConfig(
                store=lambda r: store, version=AgentVersion(graph="g", prompt="p"), trace_id_of=lambda r: None
            ),
        ),
        prefix="/agui",
    )
    body = {"threadId": "thread-1", "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": "一句問兩件事"}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
    assert resp.status_code == 200
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")], manifest


async def test_limit_in_open_exit_stops_before_the_third_tool_call_and_answers_with_what_it_has() -> None:
    calls: list[str] = []
    model = _greedy()
    agent = IntentRouter(flows={"open": _limited_exit(calls, model)}, default_flow="open", checkpointer=MemorySaver())
    store = FakeStore()

    events, manifest = await _run_over_agui(agent, store)

    # 第 3 次帶工具的呼叫前停下：工具只跑兩次；收尾那一次不綁工具
    assert calls == ["x1", "x2"]
    assert model.i == 3 and model.seen_tools == [1, 1, 0]
    # 不丟錯、走後段：使用者收到的是後段改寫過的收尾回答，LangChain 的英文假回覆不送
    types = [e["type"] for e in events]
    assert "RUN_ERROR" not in types
    sent = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert sent == REWRITTEN, f"回答沒經過後段，或送了別的：{sent!r}"
    # 結果記 limit_reached；事件與紀錄看得到是哪一個上限
    finished = next(e for e in events if e["type"] == "RUN_FINISHED")
    assert finished["result"]["outcome"] == LIMIT_REACHED
    steps = [e for e in events if e["type"] == "STEP_FINISHED"]
    acted = [e["stepName"] for e in steps if e["metadata"].get("effect") == LIMIT_REACHED]
    assert acted == ["open/ModelCallLimitMiddleware.before_model"]
    [answer] = store.answers
    assert answer.outcome == LIMIT_REACHED and answer.answer == REWRITTEN
    timing = {n.node: n for n in answer.timing.nodes} if answer.timing else {}
    assert timing["open/ModelCallLimitMiddleware.before_model"].effect == LIMIT_REACHED
    assert timing["open/kit_loop.after_agent"].model_calls == 1, "收尾呼叫要記在 kit_loop.after_agent"
    # 領域層：查了兩次、查到上限那一句；沒起作用的 middleware 節點不出現
    lines = domain_lines(manifest, [step_from_event(e["stepName"], e["metadata"]) for e in steps])
    assert lines.count("查資料：x1") == 1 and lines.count("查資料：x2") == 1
    assert lines.count(LIMIT_LINE) == 1
    assert not any("Middleware" in line or line.startswith("kit_loop") for line in lines), lines
    validate_manifest(manifest.to_json())


async def test_limit_in_open_exit_does_not_stream_before_after_nodes() -> None:
    """驗收 3：開放出口不串流，收尾回答也一樣：後段檢查前的 token 不出現。

    同一個 router 另掛一個串流的 ReAct 子圖：它的模型節點也叫 `model`，串流白名單因此有這個名字。"""
    streaming = build_react_subgraph(llm=StreamingFake(responses=[]), tools=[_lookup([])], system_prompt="s")
    agent = IntentRouter(
        flows={"open": _limited_exit([], _greedy()), "react": streaming},
        default_flow="open",
        checkpointer=MemorySaver(),
    )
    texts = [
        json.loads(ev["data"])["chunk"]
        async for ev in agent.astream_events(thread_id="t-1", message="一句問兩件事")
        if ev.get("event") == "text"
    ]
    sent = "".join(texts)
    assert "機密" not in sent and "limit" not in sent.lower(), f"後段之前的內容送出去了：{sent!r}"
    assert sent == REWRITTEN


async def test_limit_message_is_not_kept_in_history() -> None:
    agent = IntentRouter(flows={"open": _limited_exit([], _greedy())}, default_flow="open", checkpointer=MemorySaver())
    await agent.chat(thread_id="t-2", message="一句問兩件事")
    state = await agent.get_compiled_graph().aget_state({"configurable": {"thread_id": "t-2"}})
    texts = [str(m.content) for m in state.values["messages"]]
    assert not any("limit" in t.lower() for t in texts), texts
    assert texts[-1] == REWRITTEN


async def test_limit_in_react_subgraph_streams_the_closing_answer() -> None:
    model = StreamingFake(responses=[_call(1), AIMessage(content="收尾回答")])
    flow = build_react_subgraph(
        llm=model, tools=[_lookup([])], system_prompt="s", middleware=[ModelCallLimitMiddleware(run_limit=1)]
    )
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver())
    texts = [
        json.loads(ev["data"])["chunk"]
        async for ev in agent.astream_events(thread_id="t-3", message="嗨")
        if ev.get("event") == "text"
    ]
    assert len(texts) > 1 and "".join(texts) == "收尾回答"
    assert model.seen_tools == [1, 0]


async def test_tool_call_limit_with_end_also_closes_with_an_answer() -> None:
    calls: list[str] = []
    model = StreamingFake(responses=[_call(1), _call(2), AIMessage(content="收尾回答")])
    flow = build_react_subgraph(
        llm=model, tools=[_lookup(calls)], system_prompt="s",
        middleware=[ToolCallLimitMiddleware(run_limit=1, exit_behavior="end")],
    )
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver())
    timing = TurnTimingCollector()
    reply = await agent.chat(thread_id="t-4", message="嗨", callbacks=[timing])
    assert reply == "收尾回答" and calls == ["x1"]
    summary = timing.summary()
    assert summary is not None
    assert [n.effect for n in summary.nodes if n.effect] == [LIMIT_REACHED]


async def test_without_middleware_no_limit_effect_and_no_closing_call() -> None:
    model = StreamingFake(responses=[_call(1), AIMessage(content="答案")])
    flow = build_react_subgraph(llm=model, tools=[_lookup([])], system_prompt="s")
    agent = IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=MemorySaver())
    timing = TurnTimingCollector()
    assert await agent.chat(thread_id="t-5", message="嗨", callbacks=[timing]) == "答案"
    summary = timing.summary()
    assert summary is not None
    assert model.seen_tools == [1, 1]
    assert not any(n.effect for n in summary.nodes)
    closing = [n for n in summary.nodes if n.node.endswith("kit_loop.after_agent")]
    assert closing and all(n.model_calls == 0 for n in closing)


# ── kit middleware 的保證 ────────────────────────────────────────────


def test_agent_state_keeps_every_chat_state_field() -> None:
    """少一個欄位不會報錯，只會在迴圈裡靜默變空（例 client_context、client_tools）。"""
    missing = set(ChatState.__annotations__) - set(ChatAgentState.__annotations__)
    assert not missing, f"ChatAgentState 少了 {sorted(missing)}"


def test_effect_ids_match_the_manifest_texts() -> None:
    """結果種類由 chat 判斷、文字在 manifest：兩邊各一份，id 不同步的話領域層只會印 id。"""
    assert {LIMIT_REACHED, TOOL_LIMITED, CONTEXT_TRIMMED, THREAD_LIMIT_REACHED} == set(EFFECT_LABELS)


async def test_middleware_name_collision_with_kit_is_refused() -> None:
    class Kit(ModelCallLimitMiddleware):
        @property
        def name(self) -> str:
            return "kit_loop"

    with pytest.raises(ValueError, match="kit_loop"):
        build_react_subgraph(llm=_greedy(), tools=[], system_prompt="s", middleware=[Kit(run_limit=1)])


async def test_closing_call_gets_system_prompt_and_tool_results() -> None:
    seen: list[list[BaseMessage]] = []

    class Recording(StreamingFake):
        def _generate(self, messages: list[BaseMessage], *a: Any, **kw: Any) -> ChatResult:
            seen.append(list(messages))
            return super()._generate(messages, *a, **kw)

    model = Recording(responses=[_call(1), AIMessage(content="答")])
    flow = build_react_subgraph(
        llm=model, tools=[_lookup([])], system_prompt="系統提示", middleware=[ModelCallLimitMiddleware(run_limit=1)]
    )
    await flow.ainvoke({"messages": [HumanMessage(content="嗨")]})
    closing = seen[-1]
    assert closing[0].content == "系統提示"
    assert any(getattr(m, "type", "") == "tool" for m in closing), "收尾呼叫要看得到已有的工具結果"
    assert not any("limit" in str(m.content).lower() for m in closing)


# ── 收尾只認上限 middleware 的假回覆 ────────────────────────────────


class _RejectInput(AgentMiddleware):
    """擋輸入的 guardrail（LangChain 文件的寫法）：自己回一則拒絕就結束。"""

    @hook_config(can_jump_to=["end"])
    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return {"messages": [AIMessage(content="這題不能回答")], "jump_to": "end"}


class _RedactAnswer(AgentMiddleware):
    """遮蔽回答的 guardrail：換一則新的 AIMessage（同一個 id）。"""

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        last = state["messages"][-1]
        return {"messages": [AIMessage(id=last.id, content="已遮蔽")]}


@pytest.mark.parametrize(("guard", "expected", "calls"), [
    (_RejectInput(), "這題不能回答", 0),
    (_RedactAnswer(), "已遮蔽", 1),
])
async def test_guardrail_replies_are_not_replaced_by_a_closing_call(guard: Any, expected: str, calls: int) -> None:
    """別的 middleware 自己產生的回覆沒有上限標記：不收尾、不多打一次模型。"""
    model = StreamingFake(responses=[AIMessage(content="原文"), AIMessage(content="不該出現的第二次")])
    flow = build_react_subgraph(llm=model, tools=[_lookup([])], system_prompt="s", middleware=[guard])
    out = await flow.ainvoke({"messages": [HumanMessage(content="嗨")]})
    assert out["messages"][-1].content == expected
    assert model.i == calls


def test_limit_middleware_given_by_the_caller_is_not_modified() -> None:
    limit = ModelCallLimitMiddleware(run_limit=1)
    build_react_subgraph(llm=_greedy(), tools=[], system_prompt="s", middleware=[limit])
    assert "abefore_model" not in vars(limit), "kit 要包在複製的實例上，呼叫端手上的不動"


@pytest.mark.parametrize("bad", [
    ModelCallLimitMiddleware(thread_limit=3),
    ToolCallLimitMiddleware(thread_limit=3),
    SummarizationMiddleware(model=GenericFakeChatModel(messages=iter([])), trigger=("messages", 5)),
])
def test_settings_that_silently_fail_in_a_flow_are_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match="thread_limit|SummarizationMiddleware"):
        build_react_subgraph(llm=_greedy(), tools=[], system_prompt="s", middleware=[bad])


async def test_mixed_server_and_client_calls_run_the_server_tool_first() -> None:
    """同一則回覆有伺服器工具與用戶端工具：先跑伺服器那個，迴圈繼續；之後只剩用戶端的才結束這一輪。"""
    calls: list[str] = []
    mixed = AIMessage(content="", tool_calls=[
        {"name": "lookup", "args": {"q": "x1"}, "id": "s-1"},
        {"name": "scroll_to", "args": {}, "id": "c-1"},
    ])
    client_only = AIMessage(content="", tool_calls=[{"name": "scroll_to", "args": {}, "id": "c-2"}])
    model = StreamingFake(responses=[mixed, client_only])
    flow = build_react_subgraph(llm=model, tools=[_lookup(calls)], system_prompt="s")
    out = await flow.ainvoke({
        "messages": [HumanMessage(content="嗨")],
        "client_tools": [{"name": "scroll_to", "description": "捲動"}],
    })
    assert calls == ["x1"], "伺服器工具沒有先跑"
    assert model.i == 2, "混合的那一則不該結束這一輪"
    assert out["messages"][-1].tool_calls[0]["name"] == "scroll_to"
