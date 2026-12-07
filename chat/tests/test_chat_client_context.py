"""用戶端宣告的「使用者現在在看什麼」：進得去，而且**不能當憑證用**。

## 兩件分開驗

**一、感知有效**：前端送的 `context` 要進 state、要渲進提示詞。

**二、它是不可信輸入**：裡面的識別碼可以描述「他在看什麼」，**不得決定「可以讀
什麼」**。

## 第二件怎麼驗才不是空的

只有渲染路徑時，「沒有發生查詢」是一條恆真的斷言，為真的理由與守衛無關。所以改驗
**結構**：渲染器是純函式，簽名裡沒有任何資料來源。哪天有人要在那裡加查詢，得先加
參數，這條測試就會紅。
"""
import inspect

from langchain_core.messages import HumanMessage, SystemMessage

from dev.chat import client_context as cc_mod
from dev.chat.client_context import render_client_context

_CTX = [{
    "description": "使用者此刻在文件頁上的位置",
    "value": {
        "activeFieldKey": "summary_section",
        "activeFieldStatus": "DONE",
        "planId": "00000000-0000-4000-8000-000000000001",
        "trackId": "00000000-0000-4000-8000-000000000002",
        "isEditing": False,
    },
}]


# ── 一、感知有效 ──────────────────────────────────────────────────────

def test_渲染出來的文字含那一格():
    out = render_client_context(_CTX)
    assert "summary_section" in out
    assert "使用者此刻在文件頁上的位置" in out


def test_沒有宣告時回空字串_提示詞一個字都不多():
    # 釘住「沒有嵌入點時行為不變」。None 或空陣列都是正常情況。
    assert render_client_context(None) == ""
    assert render_client_context([]) == ""
    assert render_client_context("不是 list") == ""


def test_形狀不對的項目跳過而不是拋():
    """這是外部輸入，形狀不保證。對話整個掛掉比少一行上下文嚴重得多。"""
    out = render_client_context([
        "不是 dict",
        {"description": "有描述沒有值"},          # value 缺 → 跳過
        {"value": "有值沒有描述"},                 # 仍要渲染
        {"description": "正常", "value": "x"},
    ])
    assert "有值沒有描述" in out
    assert "正常" in out
    assert "有描述沒有值" not in out


def test_進得了_agent_node_的提示詞():
    """跑真的 subgraph：`client_context` 在 state 裡時，LLM 收到的 SystemMessage
    要含那一格。

    斷言的是 **LLM 實際收到的 messages**，不是渲染器的回傳值：兩者中間還有
    `flow_builders` 的 `agent_node` 那段接線。"""
    import asyncio

    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from dev.chat.flow_builders import build_react_subgraph

    seen = {}

    class Spy(FakeListChatModel):
        def bind_tools(self, tools, **kw):
            return self

        async def ainvoke(self, msgs, *a, **kw):
            seen["msgs"] = msgs
            return await super().ainvoke(msgs, *a, **kw)

    g = build_react_subgraph(llm=Spy(responses=["好"]), tools=[],
                             system_prompt="你是助理。", name_for_log="t")
    asyncio.run(g.ainvoke({
        "messages": [HumanMessage(content="我現在在看哪一格")],
        "client_context": _CTX,
    }))

    sys_msg = next(m for m in seen["msgs"] if isinstance(m, SystemMessage))
    assert "你是助理。" in sys_msg.content
    assert "summary_section" in sys_msg.content, \
        "client_context 沒有進到 LLM 收到的提示詞"


def test_沒有_client_context_時提示詞不變():
    """反向：沒有宣告時提示詞**完全相同**，否則上一條可能是靠「永遠加一段東西」通過的。"""
    import asyncio

    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from dev.chat.flow_builders import build_react_subgraph

    seen = {}

    class Spy(FakeListChatModel):
        def bind_tools(self, tools, **kw):
            return self

        async def ainvoke(self, msgs, *a, **kw):
            seen["msgs"] = msgs
            return await super().ainvoke(msgs, *a, **kw)

    g = build_react_subgraph(llm=Spy(responses=["好"]), tools=[],
                             system_prompt="你是助理。", name_for_log="t")
    asyncio.run(g.ainvoke({"messages": [HumanMessage(content="嗨")]}))

    sys_msg = next(m for m in seen["msgs"] if isinstance(m, SystemMessage))
    assert sys_msg.content == "你是助理。"


# ── 二、它不是憑證（結構保證）────────────────────────────────────────

def test_渲染器是純函式_拿不到任何資料來源():
    """**context 裡的 id 不得決定可以讀什麼。**

    驗結構而不是行為：渲染器的簽名裡只有那個陣列，沒有 repository、session 或
    HTTP 用戶端，拿到 `planId` 也沒有辦法查東西。
    """
    sig = inspect.signature(render_client_context)
    assert list(sig.parameters) == ["client_context"], (
        f"渲染器多了參數 {list(sig.parameters)}——如果那是資料來源，"
        "就等於讓用戶端送的 id 可以決定讀什麼。先讀 client_context.py 的模組 docstring"
    )


def test_模組不得引入任何資料存取():
    """同一條線的另一面：模組層也不得把資料來源拉進來。

    只驗簽名的話，有人可以在模組裡 import 一個全域 session 再在函式裡用它，簽名不變
    而保證失效。

    掃的是 import 語句而不是整份原始碼：模組 docstring 本身就寫著「沒有注入任何
    repository」，掃全文會命中註解。
    """
    import ast

    tree = ast.parse(inspect.getsource(cc_mod))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")

    forbidden = ("asyncpg", "sqlalchemy", "httpx", "requests", "psycopg",
                 "dev.infra")
    for mod in imported:
        for bad in forbidden:
            assert bad not in mod, (
                f"client_context 引入了 {mod!r}——它必須是純函式模組，"
                "沒有資料來源才拿不到 context 裡的 id 去查東西"
            )
    # 釘住掃到了東西：這個模組確實有 import（json、typing），否則上面的迴圈恆真。
    assert imported, "一個 import 都沒掃到——ast 解析壞了，這條斷言是空的"


def test_渲染出來的文字明說那些_id_不是憑證():
    """給模型的那一段要自己說清楚。

    結構保證擋的是我們自己的程式碼；這一條擋的是**模型**：它看到 uuid 可能會試著
    索取內容，所以提示詞要明說那不是取用資料的憑證。
    """
    out = render_client_context(_CTX)
    assert "凭证" in out
    assert "客户端" in out
