"""用戶端工具的往返：**伺服器只轉述，不執行**。

## 流程

```
LLM 要求呼叫  →  這一輪結束，TOOL_CALL_* 送給用戶端
用戶端執行    →  addMessage({role:'tool', …})  →  **再呼叫一次 runAgent**
```

所以是**新的一輪**，不是同一條串流；那一輪的 body 裡沒有新的 user 訊息。

## 這支測什麼

四段接線各一組：宣告的正規化、呼叫的分流（用戶端或伺服器）、工具結果從 body
取出，以及「不能丟給 `ToolNode`」那條路由。
"""
import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from dev.chat.agui import _tool_results_after_last_user
from dev.chat.client_tools import client_tool_names, parse_client_tools, split_tool_calls
from dev.chat.flow_builders import build_react_subgraph

CLIENT_DECLS = [
    {"name": "scroll_to_field", "description": "捲到某一格",
     "parameters": {"type": "object", "properties": {"fieldKey": {"type": "string"}}}},
    {"name": "read_field", "description": "讀某一格"},
]


# ── 一、宣告的正規化 ────────────────────────────────────────────────

def test_形狀不對的宣告跳過而不是拋():
    """外部輸入，形狀不保證。對話整個掛掉比少一個工具嚴重。"""
    out = parse_client_tools([
        "不是 dict",
        {"name": ""},           # 空名字 → `bind_tools` 會炸
        {"name": "   "},
        {"description": "沒有名字"},
        {"name": "ok"},
    ])
    assert [t["name"] for t in out] == ["ok"]


def test_沒有參數的工具補一個空_schema():
    """給 None 的話部分 provider 的 `bind_tools` 會炸。"""
    out = parse_client_tools([{"name": "ping"}])
    assert out[0]["parameters"] == {"type": "object", "properties": {}}


def test_不是_list_時回空():
    assert parse_client_tools(None) == []
    assert parse_client_tools("tools") == []


# ── 二、呼叫的分流 ──────────────────────────────────────────────────

def test_同一則訊息裡兩種呼叫都要分出來():
    """**LLM 不知道誰執行它們**，所以不能假設只有一種。

    往其中一邊整則送的話，另一邊的呼叫會消失，LLM 下一輪會等一個永遠不來的結果，
    或乾脆編一個。
    """
    names = client_tool_names(CLIENT_DECLS)
    client, server = split_tool_calls(
        [{"name": "scroll_to_field"}, {"name": "list_records"}], names)
    assert [c["name"] for c in client] == ["scroll_to_field"]
    assert [s["name"] for s in server] == ["list_records"]


# ── 三、工具結果從 body 取出 ────────────────────────────────────────

def test_一輪多個工具結果都要取到():
    """一則 AIMessage 可以要求兩個呼叫，用戶端會各自 addMessage。
    只取最後一則的話另一個就消失了。"""
    body = {"messages": [
        {"role": "user", "content": "問題"},
        {"role": "assistant", "toolCalls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "toolCallId": "a", "content": "A"},
        {"role": "tool", "toolCallId": "b", "content": {"ok": True}},
    ]}
    out = _tool_results_after_last_user(body)
    assert [r["tool_call_id"] for r in out] == ["a", "b"]
    assert out[1]["content"] == '{"ok": true}'   # 非字串序列化成 JSON


def test_更早輪次的工具結果不得混進來():
    """AG-UI 每個 run 都送整串歷史，所以切在最後一則 user 之後。"""
    body = {"messages": [
        {"role": "user", "content": "舊問題"},
        {"role": "tool", "toolCallId": "old", "content": "舊結果"},
        {"role": "user", "content": "新問題"},
        {"role": "tool", "toolCallId": "new", "content": "新結果"},
    ]}
    assert [r["tool_call_id"] for r in _tool_results_after_last_user(body)] == ["new"]


def test_沒有工具結果時回空_走原本那條():
    assert _tool_results_after_last_user({"messages": [{"role": "user", "content": "x"}]}) == []


def test_沒有_toolCallId_的跳過():
    """`tool_call_id` 對不上那一則 AIMessage 的呼叫 id 時，多數 provider 會拒絕
    整個請求，而錯誤訊息通常只說「messages 無效」。寧可少一筆。"""
    body = {"messages": [
        {"role": "user", "content": "x"},
        {"role": "tool", "content": "沒有 id"},
    ]}
    assert _tool_results_after_last_user(body) == []


# ── 四、路由：用戶端工具**不得**進 ToolNode ────────────────────────

class _Bindable(FakeListChatModel):
    """記下最後一次 `bind_tools` 收到什麼，並回傳預設的 AIMessage。"""

    bound: list = []
    reply: AIMessage | None = None

    def bind_tools(self, tools, **kw):
        type(self).bound = list(tools)
        return self

    async def ainvoke(self, msgs, *a, **kw):
        return type(self).reply or AIMessage(content="好")


@tool
def list_records() -> str:
    """伺服器側工具。"""
    return "三筆"


def _run(state):
    llm = _Bindable(responses=["好"])
    g = build_react_subgraph(llm=llm, tools=[list_records],
                             system_prompt="你是助理。", name_for_log="t")
    return asyncio.run(g.ainvoke(state)), llm


def test_用戶端宣告會被綁到_LLM_上():
    _Bindable.reply = AIMessage(content="好")
    _, llm = _run({"messages": [HumanMessage(content="嗨")], "client_tools": CLIENT_DECLS})
    names = {t["name"] if isinstance(t, dict) else t.name for t in type(llm).bound}
    assert "scroll_to_field" in names, "用戶端宣告沒有被綁上去，LLM 不知道它存在"
    assert "list_records" in names, "伺服器側工具被擠掉了"


def test_沒有用戶端宣告時只綁伺服器的():
    _Bindable.reply = AIMessage(content="好")
    _, llm = _run({"messages": [HumanMessage(content="嗨")]})
    names = {t["name"] if isinstance(t, dict) else t.name for t in type(llm).bound}
    assert names == {"list_records"}


def test_用戶端工具呼叫讓這一輪結束_不進_ToolNode():
    """**這一條是這一半的核心。**

    `ToolNode` 會去找同名的 Python 實作，用戶端工具沒有。結果是拋「找不到工具」，
    或更糟，靜默回一個空結果而 LLM 據此編造。

    所以路由要回 END，讓 SSE 層把呼叫送給用戶端。
    """
    _Bindable.reply = AIMessage(
        content="",
        tool_calls=[{"name": "scroll_to_field", "args": {"fieldKey": "goals"},
                     "id": "call-1", "type": "tool_call"}],
    )
    out, _ = _run({"messages": [HumanMessage(content="捲到目標")], "client_tools": CLIENT_DECLS})
    # 沒有 ToolMessage ＝ 沒有進 ToolNode
    assert not any(isinstance(m, ToolMessage) for m in out["messages"]), \
        "用戶端工具被丟進 ToolNode 了：那裡沒有它的實作"
    last = out["messages"][-1]
    assert getattr(last, "tool_calls", None), "呼叫不見了，SSE 層就沒有東西可以送"


def test_伺服器工具呼叫照舊進_ToolNode():
    """反向：不要為了放行用戶端工具而把伺服器那條也關掉。"""
    calls = iter([
        AIMessage(content="", tool_calls=[{"name": "list_records", "args": {},
                                          "id": "s-1", "type": "tool_call"}]),
        AIMessage(content="查到三筆"),
    ])

    class Seq(_Bindable):
        async def ainvoke(self, msgs, *a, **kw):
            return next(calls)

    llm = Seq(responses=["好"])
    g = build_react_subgraph(llm=llm, tools=[list_records],
                             system_prompt="你是助理。", name_for_log="t")
    out = asyncio.run(g.ainvoke({"messages": [HumanMessage(content="今天幾筆")],
                                 "client_tools": CLIENT_DECLS}))
    assert any(isinstance(m, ToolMessage) for m in out["messages"]), \
        "伺服器側工具沒有被執行：路由把它也送去 END 了"
