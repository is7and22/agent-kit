"""LLM token 外流白名單（`@llm_reply_node`）。

守的洩漏：flow 先用 LLM 抽關鍵字、再由樣板節點回覆時，若預設把所有 LLM token
串給使用者，抽取節點的中間結果會疊在回覆開頭，看起來像模型講話結巴。
"""
import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.declare import collect_llm_reply_nodes, llm_reply_node, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState


class _FakeStreamingLLM:
    """吐固定 token 的假 LLM。用真的 LangChain runnable 介面，讓 `astream_events`
    產生貨真價實的 `on_chat_model_stream` 事件；用 mock 事件驗這條路徑會驗到假的。"""

    def __init__(self, text: str):
        self._text = text

    async def ainvoke(self, *_args, **_kwargs):
        return AIMessage(content=self._text)


def _flow_with_internal_llm_node(secret: str):
    """一個「用 LLM 做內部抽取、再由樣板節點回覆」的 flow。"""
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    llm = FakeListChatModel(responses=[secret])

    async def understand_turn_node(state: ChatState) -> dict:
        # 內部抽取：這個節點的 LLM 輸出**不是**回覆，不該給使用者看
        await llm.ainvoke([{"role": "user", "content": "抽關鍵字"}])
        return {}

    @text_reply_node
    async def reply_node(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="這才是要給使用者看的回覆")]}

    builder = StateGraph(ChatState)
    builder.add_node("understand_turn", understand_turn_node)
    builder.add_node("reply", reply_node)
    builder.add_edge(START, "understand_turn")
    builder.add_edge("understand_turn", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _flow_with_declared_llm_node(text: str):
    """一個把 LLM 輸出當回覆的 flow：ReAct 那種形狀，有宣告。"""
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    llm = FakeListChatModel(responses=[text])

    @llm_reply_node
    async def agent_node(state: ChatState) -> dict:
        msg = await llm.ainvoke([{"role": "user", "content": "hi"}])
        return {"messages": [msg]}

    builder = StateGraph(ChatState)
    builder.add_node("agent", agent_node)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    return builder.compile()


async def _collect_text(agent, thread_id: str) -> str:
    out = []
    async for ev in agent.astream_events(thread_id=thread_id, message="幫範例公司建一筆"):
        if ev.get("event") == "text":
            out.append(json.loads(ev["data"])["chunk"])
    return "".join(out)


@pytest.mark.asyncio
async def test_undeclared_llm_node_tokens_never_reach_the_user():
    """🔑 這就是那個洩漏。未宣告節點的 LLM token 不得出現在 `event: text`。

    沒有白名單的話會拿到「範例公司這才是要給使用者看的回覆」：兩段疊在一起，看起來
    像模型講話結巴，而不像資料流出錯。
    """
    agent = IntentRouter(
        flows={"create_record": _flow_with_internal_llm_node("範例公司")},
        default_flow="create_record",
        checkpointer=MemorySaver(),
        confidence_threshold=0.5,
    )
    text = await _collect_text(agent, "leak-1")

    assert "範例公司" not in text, f"抽取節點的 LLM 中間結果外流了：{text!r}"
    assert text == "這才是要給使用者看的回覆"


@pytest.mark.asyncio
async def test_declared_llm_node_still_streams():
    """白名單的反面：有宣告的節點要照常串流。

    漏貼的失效方向相反（回覆整個不見），所以這條同樣要守：只有一邊有測試的話，
    修 A 會默默弄壞 B。
    """
    agent = IntentRouter(
        flows={"chat": _flow_with_declared_llm_node("這是 LLM 的回覆")},
        default_flow="chat",
        checkpointer=MemorySaver(),
        confidence_threshold=0.5,
    )
    assert "這是 LLM 的回覆" in await _collect_text(agent, "ok-1")


def test_marker_is_collected_from_compiled_graph():
    """收集機制本身要驗：它走 LangGraph 的內部結構（`PregelNode.bound.afunc`），
    上游改掉的話會默默變成空集合，而空集合在白名單語意下是「全部丟掉」。"""
    assert collect_llm_reply_nodes(_flow_with_declared_llm_node("x")) == {"agent"}
    assert collect_llm_reply_nodes(_flow_with_internal_llm_node("x")) == set()


def test_react_subgraph_declares_its_agent_node():
    """`build_react_subgraph` 是目前唯一該串流 LLM 的通用機制，漏貼會讓用它的
    flow 完全不回話。

    用最小的假 LLM（只要 `bind_tools` 與 `ainvoke`）而不是 `FakeListChatModel`：
    後者沒實作 `bind_tools`，而這裡要驗的是 marker 收不收得到，不是 LLM 行為。
    """
    from dev.chat.flow_builders import build_react_subgraph

    class _Bindable:
        def bind_tools(self, _tools):
            return self

        async def ainvoke(self, _msgs):
            return AIMessage(content="hi")

    graph = build_react_subgraph(llm=_Bindable(), tools=[], system_prompt="s")
    assert "model" in collect_llm_reply_nodes(graph)   # create_agent 的模型節點（舊名 agent）
