"""Routing 的開放出口（`dev.chat.open_exit.build_react_open_exit`）。對照單子驗收 1–3。

假模型第一次要求呼叫唯讀工具、第二次回答「原文含 機密」；後段節點把「機密」換成「＊＊」。
看得到「＊＊」才證明後段節點跑過，只看「有回答」會在後段沒接上時照樣綠。

假模型會真的串流（逐字產生 `on_chat_model_stream`）：不串流的假模型驗不到「原文 token 沒送出」。
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from collections.abc import Iterator

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool, tool
from langgraph.checkpoint.memory import MemorySaver

from dev.chat.declare import Effect, domain_tool, llm_reply_node, text_reply_node
from dev.chat.flow_builders import build_react_subgraph, build_static_reply_subgraph
from dev.chat.intent_classifier import IntentResult
from dev.chat.intent_router import IntentRouter
from dev.chat.open_exit import NotReadOnlyToolError, build_react_open_exit
from dev.chat.state import ChatState
from dev.chat.turn_timing import TurnTimingCollector
from dev.manifest import LabelFile, build_manifest, validate_manifest
from dev.manifest.flowread import flow_structure, node_ids, route_names

RAW = "查到了，原文含機密"
REWRITTEN = "查到了，原文含＊＊"


class StreamingFake(BaseChatModel):
    """照清單回；串流時文字逐字送出、工具呼叫一次送出。ReAct 迴圈會 bind_tools，這裡不管工具。"""

    responses: list[AIMessage]
    i: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-streaming"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self

    def _next(self) -> AIMessage:
        msg = self.responses[self.i]
        self.i += 1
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
        if not isinstance(msg.content, str):   # content block 清單：一次送出
            yield ChatGenerationChunk(message=AIMessageChunk(content=msg.content))
            return
        for ch in str(msg.content):
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=ch))
            if run_manager is not None:
                run_manager.on_llm_new_token(ch, chunk=chunk)
            yield chunk


def _call(name: str = "lookup") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": {"q": "x"}, "id": f"call-{name}"}])


def _model(*responses: AIMessage) -> StreamingFake:
    return StreamingFake(responses=list(responses) or [_call(), AIMessage(content=RAW)])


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


def _exit(calls: list[str]) -> Any:
    return build_react_open_exit(
        llm=_model(), tools=[_lookup(calls)], system_prompt="只用唯讀工具回答", after=[("redact", redact)]
    )


# ── 驗收 1：唯讀靠宣告，沒宣告就擋 ─────────────────────────────────


def _tool(name: str, metadata: dict[str, Any] | None) -> BaseTool:
    @tool(name)
    def fn(q: str) -> str:
        """假工具。"""
        return q

    fn.metadata = metadata
    return fn


@pytest.mark.parametrize(
    ("metadata", "reason"),
    [
        (None, "沒有宣告唯讀"),
        ({}, "沒有宣告唯讀"),
        ({"effect": "write"}, "effect='write'"),
        ({"effect": "ui"}, "effect='ui'"),
        ({"readOnlyHint": False}, "readOnlyHint=False"),
        ({"readOnlyHint": "true"}, "readOnlyHint='true'"),
        ({"effect": "read", "readOnlyHint": False}, "readOnlyHint=False"),  # 兩種宣告互相矛盾
    ],
)
def test_tool_without_read_only_declaration_fails_at_build(metadata: dict[str, Any] | None, reason: str) -> None:
    """名字叫 get_* 也一樣擋：只看宣告。錯誤訊息指名工具、說原因與怎麼改。"""
    with pytest.raises(NotReadOnlyToolError) as err:
        build_react_open_exit(
            llm=_model(), tools=[_lookup([]), _tool("get_record", metadata)], system_prompt="s", after=()
        )
    message = str(err.value)
    assert set(err.value.tools) == {"get_record"}
    assert "`get_record`" in message and reason in message
    assert "domain_tool(effect=Effect.READ)" in message and "readOnlyHint: true" in message


@pytest.mark.parametrize("metadata", [{"effect": "read"}, {"readOnlyHint": True}, {"readOnlyHint": True, "title": "查"}])
def test_declared_read_only_tools_pass(metadata: dict[str, Any]) -> None:
    build_react_open_exit(llm=_model(), tools=[_tool("lookup", metadata)], system_prompt="s", after=())


def test_after_is_required_and_cannot_reuse_reserved_names() -> None:
    with pytest.raises(TypeError):
        build_react_open_exit(llm=_model(), tools=[], system_prompt="s")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="exit_reply"):
        build_react_open_exit(llm=_model(), tools=[], system_prompt="s", after=[("exit_reply", redact)])


@pytest.mark.parametrize("marker", [text_reply_node, llm_reply_node])
def test_after_node_cannot_send_the_reply_itself(marker: Any) -> None:
    """後段節點自己送會讓使用者收到兩份，或收到未經檢查的原文。"""

    async def check(state: ChatState) -> dict[str, Any]:
        return {}

    with pytest.raises(ValueError, match="回覆節點"):
        build_react_open_exit(llm=_model(), tools=[], system_prompt="s", after=[("check", marker(check))])


# ── 驗收 2：一輪走出口 ─────────────────────────────────────────────


class _Classifier:
    """「已知問題」「查詢問題」認得，其餘信心很低：低於門檻就走 default_flow。"""

    async def classify(self, message: str) -> IntentResult:
        name = {"已知問題": "known", "查詢問題": "react"}.get(message)
        return IntentResult(name=name or "known", confidence=0.9 if name else 0.1)


def _router(calls: list[str]) -> IntentRouter:
    """有一條一般的 ReAct flow：它的模型節點有 `@llm_reply_node`，出口的原文不得因此被放行。"""
    react = build_react_subgraph(llm=_model(AIMessage(content="查詢流程的回答")), tools=[], system_prompt="s")
    return IntentRouter(
        flows={
            "known": build_static_reply_subgraph("固定流程的回答", label="固定"),
            "react": react,
            "open": _exit(calls),
        },
        default_flow="open",
        intent_classifier=_Classifier(),
        confidence_threshold=0.5,
        checkpointer=MemorySaver(),
    )


def _labels(agent: IntentRouter) -> LabelFile:
    structure = flow_structure(agent.get_compiled_graph())
    assert structure is not None
    return LabelFile(
        nodes={i: {"label": i, "domain": None} for i in node_ids(structure)},
        routes={r: {"label": r} for r in route_names(structure)},
    )


async def test_one_turn_through_the_exit() -> None:
    calls: list[str] = []
    agent = _router(calls)
    timing = TurnTimingCollector()

    reply = await agent.chat(thread_id="t-1", message="一句問兩件事", callbacks=[timing])

    assert calls == ["x"], "模型要求的唯讀工具沒有被呼叫"
    assert reply == REWRITTEN, f"回答沒經過後段節點：{reply!r}"
    summary = timing.summary()
    assert summary is not None
    assert "open/model" in [n.node for n in summary.nodes]

    manifest = build_manifest(agent, labels=_labels(agent), id="demo", name="示範")
    exits = [n.id for n in manifest.nodes if n.metadata.open_exit]
    assert exits == ["open/model"]
    assert manifest.schema_version == 3   # 3 版加了領域層與技術層的欄位
    validate_manifest(manifest.to_json())


async def test_known_question_does_not_take_the_exit() -> None:
    calls: list[str] = []
    reply = await _router(calls).chat(thread_id="t-2", message="已知問題")
    assert reply == "固定流程的回答" and calls == []


async def test_empty_after_still_replies() -> None:
    graph = build_react_open_exit(llm=_model(), tools=[_lookup([])], system_prompt="s", after=())
    agent = IntentRouter(flows={"open": graph}, default_flow="open", checkpointer=MemorySaver())
    assert await agent.chat(thread_id="t-3", message="嗨") == RAW


# ── 驗收 3：接在 default_flow，使用者收到的是後段處理過的回覆 ──────


async def test_unclassified_question_streams_only_the_checked_reply() -> None:
    """模型的原文 token 不得串出去；使用者收到的是後段改寫過的那一份，只一份。"""
    agent = _router([])
    texts: list[str] = []
    async for ev in agent.astream_events(thread_id="t-4", message="一句問兩件事"):
        if ev.get("event") == "text":
            texts.append(json.loads(ev["data"])["chunk"])

    sent = "".join(texts)
    assert "機密" not in sent, f"未經後段的原文送出去了：{sent!r}"
    assert sent == REWRITTEN


async def test_react_flow_in_the_same_router_still_streams() -> None:
    """反面：一般 ReAct flow 的 token 照常串流。"""
    agent = _router([])
    texts = [
        json.loads(ev["data"])["chunk"]
        async for ev in agent.astream_events(thread_id="t-5", message="查詢問題")
        if ev.get("event") == "text"
    ]
    assert len(texts) > 1 and "".join(texts) == "查詢流程的回答"


# ── 審查補的：撞名、另加回答、未綁定的呼叫、content block ──────────


def test_after_node_named_like_another_flows_reply_node_is_refused() -> None:
    """回覆白名單只認節點名：後段節點與別的 flow 的 `@llm_reply_node` 同名，它的 token 會被放行。"""
    # 一般 ReAct flow 的回覆節點（model、kit_loop.after_agent）跟出口的迴圈同名，後段節點用不到這兩個名字
    # （建構時就擋，見下一條）；這裡用固定回覆 flow 的 `reply`
    known = build_static_reply_subgraph("固定回答", label="固定")   # 回覆節點叫 reply
    exit_flow = build_react_open_exit(llm=_model(), tools=[], system_prompt="s", after=[("reply", redact)])
    with pytest.raises(ValueError, match="reply"):
        IntentRouter(flows={"known": known, "open": exit_flow}, default_flow="open", checkpointer=MemorySaver())


def test_after_node_cannot_take_a_loop_node_name() -> None:
    with pytest.raises(ValueError, match="撞名"):
        build_react_open_exit(llm=_model(), tools=[], system_prompt="s", after=[("model", redact)])


def test_exit_model_node_sharing_a_name_with_a_streaming_flow_is_allowed() -> None:
    """兩邊的模型節點都叫 model：出口的模型呼叫帶 nostream 標籤，白名單同名也不放行，所以不擋。"""
    react = build_react_subgraph(llm=_model(), tools=[], system_prompt="s")
    IntentRouter(flows={"react": react, "open": _exit([])}, default_flow="open", checkpointer=MemorySaver())


async def test_after_node_appending_instead_of_replacing_fails() -> None:
    """另加一則：使用者看到改寫版，但未經檢查的原文留在對話歷史。"""

    async def append(state: ChatState) -> dict[str, Any]:
        return {"messages": [AIMessage(content="另一份")]}

    graph = build_react_open_exit(llm=_model(), tools=[_lookup([])], system_prompt="s", after=[("append", append)])
    agent = IntentRouter(flows={"open": graph}, default_flow="open", checkpointer=MemorySaver())
    with pytest.raises(RuntimeError, match="同一個 id"):
        await agent.chat(thread_id="t-6", message="嗨")


async def test_unbound_tool_call_is_dropped() -> None:
    """模型照歷史喊出沒綁定的工具（例如前幾輪的用戶端工具）：拿掉，不留沒有結果的呼叫。"""
    mixed = AIMessage(
        content="答案",
        tool_calls=[{"name": "fill_form", "args": {}, "id": "call-ui"}],
    )
    graph = build_react_open_exit(llm=_model(mixed), tools=[_lookup([])], system_prompt="s", after=())
    agent = IntentRouter(flows={"open": graph}, default_flow="open", checkpointer=MemorySaver())
    assert await agent.chat(thread_id="t-7", message="嗨") == "答案"
    state = await agent.get_compiled_graph().aget_state({"configurable": {"thread_id": "t-7"}})
    assert all(not getattr(m, "tool_calls", None) for m in state.values["messages"])


async def test_unbound_tool_use_block_is_dropped_too() -> None:
    blocks = AIMessage(
        content=[{"type": "text", "text": "答案"}, {"type": "tool_use", "id": "call-ui", "name": "fill_form", "input": {}}],
        tool_calls=[{"name": "fill_form", "args": {}, "id": "call-ui"}],
    )
    graph = build_react_open_exit(llm=StreamingFake(responses=[blocks]), tools=[], system_prompt="s", after=())
    agent = IntentRouter(flows={"open": graph}, default_flow="open", checkpointer=MemorySaver())
    assert await agent.chat(thread_id="t-9", message="嗨") == "答案"
    state = await agent.get_compiled_graph().aget_state({"configurable": {"thread_id": "t-9"}})
    assert state.values["messages"][-1].content == [{"type": "text", "text": "答案"}]


async def test_content_blocks_are_sent_as_text_only() -> None:
    """模型回 content block 清單時只送文字，thinking 這類 block 不送。"""
    blocks = AIMessage(content=[{"type": "thinking", "thinking": "內心話"}, {"type": "text", "text": "答案"}])
    graph = build_react_open_exit(llm=StreamingFake(responses=[blocks]), tools=[], system_prompt="s", after=())
    agent = IntentRouter(flows={"open": graph}, default_flow="open", checkpointer=MemorySaver())
    texts = [
        json.loads(ev["data"])["chunk"]
        async for ev in agent.astream_events(thread_id="t-8", message="嗨")
        if ev.get("event") == "text"
    ]
    assert texts == ["答案"]


def test_marker_matches_what_build_manifest_reads() -> None:
    """兩邊各寫一份字串（chat 不載入 dev.manifest），值不同的話 manifest 永遠標不出出口。"""
    import dev.chat.open_exit as open_exit
    import dev.manifest

    assert open_exit.OPEN_EXIT_MARKER == dev.manifest.OPEN_EXIT_MARKER
