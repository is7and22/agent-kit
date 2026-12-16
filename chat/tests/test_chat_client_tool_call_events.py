"""用戶端工具呼叫的 AG-UI 事件：**次數**要對，不只是「有發」。

## 要防的失效

同一個 `toolCallId` 的 START／ARGS／END 三元組重複發了好幾次，用戶端收到多個
「完整的呼叫」後要嘛去重、要嘛判定錯亂，兩種都不會執行；而後端照樣發了
`RUN_FINISHED`，自認正常結束。兩邊都沒有東西會紅。

## 根因：`on_chain_end` 每一層都發一次

巢狀 subgraph 的同一批 messages 會在內層節點、subgraph、flow、父圖各觸發一次
`on_chain_end`，每次的 output 都有那則帶 `tool_calls` 的 AIMessage。所以只驗
「客戶端呼叫讓這一輪結束」不夠：**有發不等於發對**，要數次數。

單一呼叫的三元組與欄位、同一個 id 重複上來只送一組、沒有呼叫時不發：由 `test_chat_agui.py` 的
`test_client_tool_call_maps_to_tool_call_events` 與 `test_text_chunks_get_message_boundaries` 用完整事件序列守。
"""
import asyncio
import json

from ag_ui.core import BaseEvent, EventType

from dev.chat.agui import to_agui_events


def _run(events) -> list[BaseEvent]:
    async def src():
        for e in events:
            yield e

    async def run():
        return [ev async for ev in to_agui_events(src(), thread_id="t-1", run_id="r-1")]

    return asyncio.run(run())


def _call(cid, name="read_field", args=None):
    return {
        "event": "client_tool_call",
        "data": json.dumps(
            {"id": cid, "name": name, "args": args if args is not None else {"fieldKey": "goals"}},
            ensure_ascii=False,
        ),
    }


_DONE = {"event": "done", "data": "{}"}


def test_兩個呼叫各自成對_不交錯():
    """模型可以一次要求多個工具。兩個 id 各自要有完整的三元組，而且
    START→ARGS→END 不能交錯：用戶端靠順序組裝。"""
    evs = _run([
        _call("c1", name="read_field"),
        _call("c2", name="scroll_to_field", args={"fieldKey": "goals"}),
        _DONE,
    ])
    kinds = (EventType.TOOL_CALL_START, EventType.TOOL_CALL_ARGS, EventType.TOOL_CALL_END)
    seq = [(e.type, e.tool_call_id) for e in evs if e.type in kinds]  # type: ignore[attr-defined]
    assert seq == [
        (EventType.TOOL_CALL_START, "c1"), (EventType.TOOL_CALL_ARGS, "c1"), (EventType.TOOL_CALL_END, "c1"),
        (EventType.TOOL_CALL_START, "c2"), (EventType.TOOL_CALL_ARGS, "c2"), (EventType.TOOL_CALL_END, "c2"),
    ], f"順序交錯了：{seq}"


# ── 上游：`_stream` 的去重（根因所在的那一層）──────────────────────

def test_真的_stream_只送一個呼叫_即使_on_chain_end_發很多次():
    """**根因在這一層，所以要跑真的 `_stream`。**

    刻意不複製 `_stream` 的判斷邏輯再餵假事件：那樣驗的是複製品，`_stream` 失去
    去重之後仍然綠。這裡組一個真的 `IntentRouter`，flow 用 `build_react_subgraph`
    再掛成外層 flow 的節點，讓 LangGraph 自己產生多層 `on_chain_end`。
    """
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    from dev.chat.flow_builders import build_react_subgraph
    from dev.chat.intent_router import IntentRouter
    from dev.chat.state import ChatState

    CALL = {"name": "read_field", "args": {"fieldKey": "goals"},
            "id": "c-only-once", "type": "tool_call"}

    class Llm(FakeListChatModel):
        def bind_tools(self, tools, **kw):
            return self

        async def ainvoke(self, msgs, *a, **kw):
            return AIMessage(content="", tool_calls=[CALL])

    # 巢狀形狀：react subgraph 再被掛成外層 flow 的一個節點
    chat = build_react_subgraph(llm=Llm(responses=["x"]), tools=[],
                                system_prompt="你是助理。", name_for_log="v")
    outer = StateGraph(ChatState)
    outer.add_node("chat", chat)
    outer.add_edge(START, "chat")
    outer.add_edge("chat", END)

    router = IntentRouter(flows={"v": outer.compile()}, default_flow="v",
                          checkpointer=MemorySaver(), confidence_threshold=0.5,
                          # 讀取類工具列進白名單才會被送出。政策預設**要確認**
                          # （見 dev.chat.confirm_gate），少了這行會因「呼叫被壓住」
                          # 而紅，而這支要驗的是去重。
                          client_tools_without_confirm={"read_field"})

    async def run():
        out = []
        async for ev in router.astream_events(
            thread_id="dedup-1",
            message="讀目標",
            client_tools=[{"name": "read_field", "description": "讀某一格",
                           "parameters": {"type": "object",
                                          "properties": {"fieldKey": {"type": "string"}}}}],
        ):
            out.append(ev)
        return out

    evs = asyncio.run(run())
    calls = [json.loads(e["data"]) for e in evs if e.get("event") == "client_tool_call"]
    assert len(calls) == 1, (
        f"送出了 {len(calls)} 個 client_tool_call（ids={[c.get('id') for c in calls]}）"
    )
    assert calls[0]["id"] == "c-only-once"
    assert calls[0]["name"] == "read_field"
    assert calls[0]["args"] == {"fieldKey": "goals"}
