"""用戶端工具呼叫**跨輪**只送一次。

## 要防的失效

flow 的 `on_chain_end` 輸出帶著整段對話的 messages。上一輪已經送過、也已經有結果的
前端工具呼叫，下一輪又被當成新的送出去：同一張確認卡或同一個前端動作重複出現，
寫入類工具會再做一次。

`_stream` 原本的去重只在同一次 stream 內有效，所以單一輪的測試全綠。這裡的每一支
都至少跑兩輪，而且走完整的 `IntentRouter`（理由同 `test_chat_confirm_gate_end_to_end.py`）。
"""
import asyncio
import json

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver

from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter


def _tool(name):
    return {"name": name, "description": name,
            "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}}}


READ = _tool("read_field")
SCROLL = _tool("scroll_to_field")
WRITE = _tool("regenerate_field")


def _call(cid, name):
    return {"name": name, "args": {"fieldKey": "goals"}, "id": cid, "type": "tool_call"}


class ScriptedLlm(FakeListChatModel):
    """依序回 `script` 裡的東西：list 是 tool_calls，str 是文字。用完之後一律回文字。"""

    def __init__(self, script):
        super().__init__(responses=["x"])
        object.__setattr__(self, "_script", list(script))

    def bind_tools(self, tools, **kw):
        return self

    async def ainvoke(self, messages, *a, **kw):
        step = self._script.pop(0) if self._script else "好了。"
        if isinstance(step, list):
            return AIMessage(content="", tool_calls=step)
        return AIMessage(content=step)


def _router(script, *, without_confirm=("read_field", "scroll_to_field")):
    flow = build_react_subgraph(llm=ScriptedLlm(script), tools=[],
                                system_prompt="你是助理。", name_for_log="t")
    return IntentRouter(flows={"t": flow}, default_flow="t", checkpointer=MemorySaver(),
                        confidence_threshold=0.5,
                        client_tools_without_confirm=set(without_confirm))


async def _collect(it):
    return [ev async for ev in it]


def _sent(events):
    return [json.loads(e["data"])["id"] for e in events if e.get("event") == "client_tool_call"]


def _result(cid):
    return {"tool_call_id": cid, "content": json.dumps({"value": "提升效率"}, ensure_ascii=False)}


def test_前端帶結果回來之後_下一輪只送新的呼叫():
    """驗收 1。第一輪送 A → 前端帶 A 的結果回來 → 使用者再問一題、模型呼叫 B：只送 B。"""
    r = _router([[_call("A", "read_field")], "目標是提升效率。", [_call("B", "scroll_to_field")]])

    async def run():
        tools = [READ, SCROLL]
        first = await _collect(r.astream_events(thread_id="t1", message="目標寫了什麼", client_tools=tools))
        back = await _collect(r.astream_events(thread_id="t1", message=None, client_tools=tools,
                                               tool_results=[_result("A")]))
        second = await _collect(r.astream_events(thread_id="t1", message="捲到目標", client_tools=tools,
                                                 tool_results=[_result("A")]))
        return first, back, second

    first, back, second = asyncio.run(run())
    assert _sent(first) == ["A"]
    assert _sent(back) == [], f"帶結果回來的那一輪又送了原呼叫：{_sent(back)}"
    assert _sent(second) == ["B"], f"第二輪應該只送 B：{_sent(second)}"


def test_結果還沒回來_下一輪也不再送():
    """有沒有結果不是唯一的依據：送過的 id 記在 state，跨輪保留。

    前端沒回結果（例如執行失敗、使用者關了頁面）就直接問下一題，訊息列裡沒有 A 的
    ToolMessage。只靠「有沒有結果」判斷的話 A 會再送一次。
    """
    r = _router([[_call("A", "read_field")], "好。"])

    async def run():
        tools = [READ]
        first = await _collect(r.astream_events(thread_id="t2", message="目標寫了什麼", client_tools=tools))
        second = await _collect(r.astream_events(thread_id="t2", message="算了", client_tools=tools))
        return first, second

    first, second = asyncio.run(run())
    assert _sent(first) == ["A"]
    assert _sent(second) == [], f"送過的呼叫在下一輪又送了：{_sent(second)}"


def test_同一輪兩個呼叫_各送一次():
    """驗收 2。去重不能把同一則 AIMessage 裡的第二個呼叫吃掉；下一輪兩個都不再送。"""
    r = _router([[_call("A", "read_field"), _call("B", "scroll_to_field")]])

    async def run():
        tools = [READ, SCROLL]
        first = await _collect(r.astream_events(thread_id="t3", message="讀了再捲", client_tools=tools))
        back = await _collect(r.astream_events(thread_id="t3", message=None, client_tools=tools,
                                               tool_results=[_result("A"), _result("B")]))
        return first, back

    first, back = asyncio.run(run())
    assert _sent(first) == ["A", "B"], f"兩個呼叫應該各送一次：{_sent(first)}"
    assert _sent(back) == []


def test_讀取與寫入同一則_確認之後只送寫入():
    """同一則 AIMessage 有免確認的讀取 R 與要確認的寫入 W。

    第一輪 R 先送出、W 停在卡片。確認之後閘門把**同一則** AIMessage 原樣回傳，
    R 也在裡面；這一輪不能再送 R。暫停中的 checkpoint 不能寫 state（會把 interrupt
    蓋掉），所以這個情況是從 checkpoint 推回「暫停前已送過」的那些。
    """
    r = _router([[_call("R", "read_field"), _call("W", "regenerate_field")]])

    async def run():
        tools = [READ, WRITE]
        first = await _collect(r.astream_events(thread_id="t4", message="讀了再重寫", client_tools=tools))
        resumed = await _collect(r.aresume_events(thread_id="t4", decision={"confirmed": True}))
        # 前端兩個結果都沒回就問下一題：推回來的 R 也要進送出紀錄，不然這裡又送
        again = await _collect(r.astream_events(thread_id="t4", message="再說一次", client_tools=tools))
        return first, resumed, again

    first, resumed, again = asyncio.run(run())
    assert _sent(first) == ["R"]
    assert "interrupt" in [e["event"] for e in first]
    assert _sent(resumed) == ["W"], f"確認之後應該只送 W：{_sent(resumed)}"
    assert _sent(again) == [], f"下一輪又送了：{_sent(again)}"


def test_確認送出的寫入_下一輪不再送():
    """確認之後送出的 W，下一輪使用者再說話時不能再送一次（寫入會重做）。"""
    r = _router([[_call("W", "regenerate_field")], "好了。"])

    async def run():
        tools = [WRITE]
        await _collect(r.astream_events(thread_id="t5", message="重寫目標", client_tools=tools))
        resumed = await _collect(r.aresume_events(thread_id="t5", decision={"confirmed": True}))
        again = await _collect(r.astream_events(thread_id="t5", message="謝謝", client_tools=tools))
        return resumed, again

    resumed, again = asyncio.run(run())
    assert _sent(resumed) == ["W"]
    assert _sent(again) == [], f"確認過的寫入在下一輪又送了：{_sent(again)}"
    assert "interrupt" not in [e["event"] for e in again]


def test_取消之後_下一輪寫入仍然壓住_讀取不重送():
    """取消不記任何確認：下一輪 W 不能因為送出紀錄而變成「可以送」，R 也不再送。"""
    r = _router([[_call("R", "read_field"), _call("W", "regenerate_field")], "好。"])

    async def run():
        tools = [READ, WRITE]
        await _collect(r.astream_events(thread_id="t6", message="讀了再重寫", client_tools=tools))
        cancelled = await _collect(r.aresume_events(thread_id="t6", decision={"confirmed": False}))
        again = await _collect(r.astream_events(thread_id="t6", message="那算了", client_tools=tools))
        return cancelled, again

    cancelled, again = asyncio.run(run())
    assert _sent(cancelled) == []
    assert _sent(again) == [], f"取消之後的下一輪送了：{_sent(again)}"
