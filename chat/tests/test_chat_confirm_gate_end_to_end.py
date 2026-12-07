"""確認閘門的端到端：**寫入類工具不出卡片就不得執行。**

## 為什麼這支一定要走完整的 IntentRouter

只把那一輪路由到閘門節點擋不住發送，失敗的方式是「卡片沒出來、工具照樣送出去」，
而兩個元件各自都對：路由真的去了閘門，發送層真的照它看到的 AIMessage 發。

所以能證明這件事的只有「跑完一整輪、看事件序列」。斷言的對象是**事件流**，
不是任何一個元件的回傳值。
"""
import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from dev.chat.confirm_gate import CONFIRM_CARD_TYPE
from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter

WRITE_TOOL = {
    "name": "regenerate_field",
    "description": "重新產生某一格",
    "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}},
}
READ_TOOL = {
    "name": "read_field",
    "description": "讀某一格",
    "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}},
}


class ScriptedLlm(FakeListChatModel):
    """第一次要求呼叫工具，之後回文字。不繼承 bind_tools 的行為（假模型沒有）。"""

    def __init__(self, call):
        super().__init__(responses=["x"])
        object.__setattr__(self, "_call", call)
        object.__setattr__(self, "_n", 0)

    def bind_tools(self, tools, **kw):
        return self

    async def ainvoke(self, messages, *a, **kw):
        n = self._n + 1
        object.__setattr__(self, "_n", n)
        if n > 1:
            return AIMessage(content="好了。")
        return AIMessage(content="", tool_calls=[self._call])


def make_router(call, *, without_confirm=None):
    flow = build_react_subgraph(
        llm=ScriptedLlm(call), tools=[], system_prompt="你是助理。", name_for_log="t",
    )
    return IntentRouter(
        flows={"t": flow}, default_flow="t", checkpointer=MemorySaver(),
        confidence_threshold=0.5,
        client_tools_without_confirm=without_confirm,
    )


async def collect(it):
    return [ev async for ev in it]


def kinds(events):
    return [e.get("event") for e in events]


def tool_calls(events):
    import json
    return [json.loads(e["data"])["name"] for e in events if e.get("event") == "client_tool_call"]


WRITE_CALL = {"name": "regenerate_field", "args": {"fieldKey": "goals"},
              "id": "w1", "type": "tool_call"}
READ_CALL = {"name": "read_field", "args": {"fieldKey": "goals"},
             "id": "r1", "type": "tool_call"}


def test_write_tool_is_not_sent_before_confirmation():
    """🔑 驗收那一條。沒有卡片就沒有執行。"""
    r = make_router(WRITE_CALL, without_confirm={"read_field"})
    evs = asyncio.run(collect(r.astream_events(
        thread_id="c1", message="重新產生目標", client_tools=[WRITE_TOOL, READ_TOOL])))

    assert tool_calls(evs) == [], (
        f"寫入類工具在確認之前就被送出去了：{kinds(evs)}")
    assert "interrupt" in kinds(evs), f"卡片沒有出現：{kinds(evs)}"


def test_the_card_says_which_field_and_what_action():
    import json
    r = make_router(WRITE_CALL, without_confirm={"read_field"})
    evs = asyncio.run(collect(r.astream_events(
        thread_id="c2", message="重新產生目標", client_tools=[WRITE_TOOL])))
    card = json.loads(next(e["data"] for e in evs if e["event"] == "interrupt"))
    assert card["type"] == CONFIRM_CARD_TYPE
    action = card["payload"]["actions"][0]
    assert action["tool"] == "regenerate_field"
    assert action["fieldKey"] == "goals"


def test_confirming_sends_the_call():
    async def run():
        r = make_router(WRITE_CALL, without_confirm={"read_field"})
        await collect(r.astream_events(
            thread_id="c3", message="重新產生目標", client_tools=[WRITE_TOOL]))
        return await collect(r.aresume_events(thread_id="c3", decision={"confirmed": True}))

    evs = asyncio.run(run())
    assert tool_calls(evs) == ["regenerate_field"], (
        f"確認之後呼叫沒有被發出：使用者按了確認而什麼都沒發生：{kinds(evs)}")


def test_cancelling_never_sends_the_call_and_says_so():
    async def run():
        r = make_router(WRITE_CALL, without_confirm={"read_field"})
        await collect(r.astream_events(
            thread_id="c4", message="重新產生目標", client_tools=[WRITE_TOOL]))
        return await collect(r.aresume_events(thread_id="c4", decision={"confirmed": False}))

    evs = asyncio.run(run())
    assert tool_calls(evs) == [], f"取消了而呼叫還是被送出去：{kinds(evs)}"
    assert "text" in kinds(evs), (
        f"取消之後一個字都沒說，畫面上看起來像沒反應：{kinds(evs)}")


def test_unrecognised_decision_shape_does_not_count_as_confirmation():
    """resume 值的形狀不認得時，錯誤方向不對稱：寧可不執行。"""
    async def run():
        r = make_router(WRITE_CALL, without_confirm={"read_field"})
        await collect(r.astream_events(
            thread_id="c5", message="重新產生目標", client_tools=[WRITE_TOOL]))
        return await collect(r.aresume_events(thread_id="c5", decision={"ok": True}))

    evs = asyncio.run(run())
    assert tool_calls(evs) == [], f"形狀不認得卻被當成確認：{kinds(evs)}"


def test_whitelisted_read_tool_runs_without_a_card():
    """讀取類不該被打斷，否則嵌入式對話每問一句都跳卡片。"""
    r = make_router(READ_CALL, without_confirm={"read_field", "scroll_to_field"})
    evs = asyncio.run(collect(r.astream_events(
        thread_id="c6", message="目標寫了什麼", client_tools=[READ_TOOL])))
    assert tool_calls(evs) == ["read_field"], f"讀取類被攔了：{kinds(evs)}"
    assert "interrupt" not in kinds(evs), "讀取類跳了卡片"


def test_tool_absent_from_the_policy_is_blocked_not_allowed():
    """前端新增工具而忘了更新政策 → 擋住（多問一次），不是靜默放行。"""
    new_call = {"name": "delete_field", "args": {"fieldKey": "goals"},
                "id": "d1", "type": "tool_call"}
    new_tool = {"name": "delete_field", "description": "刪掉某一格",
                "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}}}
    r = make_router(new_call, without_confirm={"read_field"})
    evs = asyncio.run(collect(r.astream_events(
        thread_id="c7", message="刪掉目標", client_tools=[new_tool])))
    assert tool_calls(evs) == [], (
        f"沒有列進政策的工具被靜默放行了，那正是白名單要防的：{kinds(evs)}")
    assert "interrupt" in kinds(evs)


def test_no_policy_at_all_means_everything_needs_confirmation():
    r = make_router(READ_CALL)   # 不傳政策
    evs = asyncio.run(collect(r.astream_events(
        thread_id="c8", message="目標寫了什麼", client_tools=[READ_TOOL])))
    assert tool_calls(evs) == [], "政策沒設定被當成全部放行"
    assert "interrupt" in kinds(evs)
