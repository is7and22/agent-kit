"""用戶端工具呼叫的 AG-UI 事件：**次數**要對，不只是「有發」。

## 要防的失效

同一個 `toolCallId` 的 START／ARGS／END 三元組重複發了好幾次，用戶端收到多個
「完整的呼叫」後要嘛去重、要嘛判定錯亂，兩種都不會執行；而後端照樣發了
`RUN_FINISHED`，自認正常結束。兩邊都沒有東西會紅。

## 根因：`on_chain_end` 每一層都發一次

巢狀 subgraph 的同一批 messages 會在內層節點、subgraph、flow、父圖各觸發一次
`on_chain_end`，每次的 output 都有那則帶 `tool_calls` 的 AIMessage。所以只驗
「客戶端呼叫讓這一輪結束」不夠：**有發不等於發對**，要數次數。
"""
import asyncio
import json

from ag_ui.core import BaseEvent, EventType

from dev.chat.agui import encode_sse, to_agui_events


def _run(events) -> list[BaseEvent]:
    async def src():
        for e in events:
            yield e

    async def run():
        return [ev async for ev in to_agui_events(src(), thread_id="t-1", run_id="r-1")]

    return asyncio.run(run())


def _wire(events) -> list[dict]:
    """跑 `to_agui_events` 再經 `encode_sse` 轉成前端實際收到的 JSON。

    比對線材 JSON 而不是物件屬性：前端認的是 camelCase 欄位名，欄位名錯了不會
    報錯，前端只是收不到值。"""
    return [json.loads(encode_sse(ev)["data"]) for ev in _run(events)]


def _call(cid, name="read_field", args=None):
    return {
        "event": "client_tool_call",
        "data": json.dumps(
            {"id": cid, "name": name, "args": args if args is not None else {"fieldKey": "goals"}},
            ensure_ascii=False,
        ),
    }


_DONE = {"event": "done", "data": "{}"}
_START = EventType.TOOL_CALL_START.value
_ARGS = EventType.TOOL_CALL_ARGS.value
_END = EventType.TOOL_CALL_END.value


def test_一次呼叫_START_與_END_各恰好一次_線材欄位是_camelCase():
    evs = _wire([_call("c1"), _DONE])
    starts = [e for e in evs if e.get("type") == _START]
    ends = [e for e in evs if e.get("type") == _END]
    assert len(starts) == 1, f"START 發了 {len(starts)} 次"
    assert len(ends) == 1, f"END 發了 {len(ends)} 次"
    assert starts[0]["toolCallName"] == "read_field"
    assert starts[0]["toolCallId"] == "c1"


def test_ARGS_串接起來等於完整參數():
    args = {"fieldKey": "summary_section"}
    evs = _run([_call("c1", args=args), _DONE])
    deltas = [e.delta for e in evs if e.type == EventType.TOOL_CALL_ARGS]  # type: ignore[attr-defined]
    assert deltas, "一個 ARGS 都沒有：用戶端拿不到參數"
    assert json.loads("".join(deltas)) == args


def test_同一個_id_重複上來只送一組():
    """**這一條是那個失效的本體。**

    上游（`_stream`）已經去重，這裡是第二道：協定被違反時要有一個地方擋下來，
    而不是靜靜地不執行。
    """
    evs = _run([_call("c1")] * 6 + [_DONE])
    assert len([e for e in evs if e.type == EventType.TOOL_CALL_START]) == 1
    assert len([e for e in evs if e.type == EventType.TOOL_CALL_ARGS]) == 1
    assert len([e for e in evs if e.type == EventType.TOOL_CALL_END]) == 1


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


def test_沒有工具呼叫時一個_TOOL_CALL_事件都不發():
    """反向：不要為了修這個而讓每一輪都冒出工具事件。"""
    evs = _wire([{"event": "text", "data": json.dumps({"chunk": "你好"})}, _DONE])
    assert not [e for e in evs if str(e.get("type", "")).startswith("TOOL_CALL")]
    assert {_START, _ARGS, _END}.isdisjoint(e.get("type") for e in evs)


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
