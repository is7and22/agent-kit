"""用戶端送上來的工具結果要依 `tool_call_id` 去重。

## 要防的失效

用戶端每一輪送**累積的**結果，而伺服器這側的 checkpointer 已經有歷史。不去重時：

    AIMessage    refine_field  id=A
    ToolMessage  tool_call_id=A
    AIMessage    refine_field  id=B
    ToolMessage  tool_call_id=A   ← 第二次，位置錯了
    ToolMessage  tool_call_id=B

provider 的錯誤訊息指名 `A` 沒有配對，而 `A` 其實配對了兩次：錯誤訊息把人指向
相反的方向。錯的歷史進了 checkpoint 之後，整條 thread 每一次呼叫都失敗。

送出那側（`_stream` 的 `sent_client_calls`）也依 id 去重；收回這側漏掉的代價大得多。
"""
import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from dev.chat.client_tools import answered_tool_call_ids
from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter

TOOL = {"name": "refine_field", "description": "改寫",
        "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}}}


class TestAnsweredIds:
    def test_picks_up_tool_message_ids(self):
        msgs = [HumanMessage(content="x"),
                AIMessage(content="", tool_calls=[
                    {"name": "t", "args": {}, "id": "a", "type": "tool_call"}]),
                ToolMessage(content="r", tool_call_id="a")]
        assert answered_tool_call_ids(msgs) == {"a"}

    def test_a_call_without_a_result_is_not_answered(self):
        msgs = [AIMessage(content="", tool_calls=[
            {"name": "t", "args": {}, "id": "b", "type": "tool_call"}])]
        assert answered_tool_call_ids(msgs) == set()

    def test_empty_and_none(self):
        assert answered_tool_call_ids([]) == set()
        assert answered_tool_call_ids(None) == set()


class Llm(FakeListChatModel):
    """第一輪要求呼叫工具，之後回文字。"""

    def __init__(self):
        super().__init__(responses=["x"])
        object.__setattr__(self, "_n", 0)

    def bind_tools(self, tools, **kw):
        return self

    async def ainvoke(self, messages, *a, **kw):
        n = self._n + 1
        object.__setattr__(self, "_n", n)
        if n == 1:
            return AIMessage(content="", tool_calls=[
                {"name": "refine_field", "args": {"fieldKey": "goals"},
                 "id": "call-A", "type": "tool_call"}])
        return AIMessage(content="好了。")


def _router():
    flow = build_react_subgraph(llm=Llm(), tools=[], system_prompt="你是助理。",
                                name_for_log="t")
    return IntentRouter(flows={"t": flow}, default_flow="t",
                        checkpointer=MemorySaver(), confidence_threshold=0.5,
                        client_tools_without_confirm={"refine_field"})


async def _drain(it):
    return [e async for e in it]


def _messages_of(router, thread_id):
    async def go():
        st = await router._get_graph().aget_state(
            {"configurable": {"thread_id": thread_id}})
        return (st.values or {}).get("messages") or []
    return asyncio.run(go())


def test_resending_the_same_tool_result_does_not_duplicate_it():
    """🔑 同一筆結果送兩次，訊息列裡只能有一則。"""
    r = _router()

    async def go():
        await _drain(r.astream_events(thread_id="d1", message="改寫目標",
                                      client_tools=[TOOL]))
        # 第一次回傳結果
        await _drain(r.astream_events(
            thread_id="d1", message=None, client_tools=[TOOL],
            tool_results=[{"tool_call_id": "call-A", "content": '{"ok":false}'}]))
        # 用戶端下一輪**又把同一筆送上來**（它送的是累積的結果）
        await _drain(r.astream_events(
            thread_id="d1", message=None, client_tools=[TOOL],
            tool_results=[{"tool_call_id": "call-A", "content": '{"ok":false}'}]))
    asyncio.run(go())

    msgs = _messages_of(r, "d1")
    y014 = [m for m in msgs if getattr(m, "tool_call_id", None) == "call-A"]
    assert len(y014) == 1, (
        f"call-A 的結果出現 {len(y014)} 次：重複的那一筆會卡在別人的 AIMessage "
        f"與它自己的結果之間，provider 回 400，而且錯的歷史進 checkpoint 之後"
        f"整條 thread 永久壞掉")


def test_every_call_still_gets_exactly_one_result():
    """去重不得把**沒有**被回答過的結果也擋掉。"""
    r = _router()

    async def go():
        await _drain(r.astream_events(thread_id="d2", message="改寫目標",
                                      client_tools=[TOOL]))
        await _drain(r.astream_events(
            thread_id="d2", message=None, client_tools=[TOOL],
            tool_results=[{"tool_call_id": "call-A", "content": '{"ok":true}'}]))
    asyncio.run(go())

    msgs = _messages_of(r, "d2")
    calls = {c["id"] for m in msgs for c in (getattr(m, "tool_calls", None) or [])}
    answered = answered_tool_call_ids(msgs)
    assert calls, "測試本身沒有產生任何工具呼叫"
    assert calls == answered, f"有呼叫沒有結果：{calls - answered}"


def test_mixed_batch_keeps_only_the_new_one():
    """累積送上來時，只有新的那一筆該進去。"""
    r = _router()

    async def go():
        await _drain(r.astream_events(thread_id="d3", message="改寫目標",
                                      client_tools=[TOOL]))
        await _drain(r.astream_events(
            thread_id="d3", message=None, client_tools=[TOOL],
            tool_results=[{"tool_call_id": "call-A", "content": '{"ok":false}'}]))
        # 舊的 ＋ 一筆新的
        await _drain(r.astream_events(
            thread_id="d3", message=None, client_tools=[TOOL],
            tool_results=[
                {"tool_call_id": "call-A", "content": '{"ok":false}'},
                {"tool_call_id": "call-B", "content": '{"ok":true}'},
            ]))
    asyncio.run(go())

    msgs = _messages_of(r, "d3")
    ids = [getattr(m, "tool_call_id", None) for m in msgs
           if getattr(m, "tool_call_id", None)]
    assert ids.count("call-A") == 1, f"call-A 重複了：{ids}"
    assert ids.count("call-B") == 1, f"新的那筆沒進去或重複了：{ids}"
