"""共用層 conformance：用一個最小的 echo agent 證明 chat 機制自足。

只有一個 flow、回固定字串，完全不碰任何領域套件。跑得起來證明共用層自足；有人把
領域內容塞進共用層，這裡先壞。

這個 echo agent 就是「新項目」的完整樣貌：一個 flow（`_build_echo_flow`）加一個組裝
點（`_build_echo_agent`）。它曾抓到一個單一領域 agent 看不見的 bug：flow 註冊名與其
內部樣板回覆節點同名時，`event: text` 會發兩次（見
`test_no_duplicate_text_when_flow_name_equals_node_name`）。這類 bug 只有第二個 agent
才看得見。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import textwrap

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.declare import Checkpoint, implements, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.chat.turn_interceptor import InterceptResult

# ── 這就是「新項目」需要寫的全部東西 ────────────────────────────────────
#
# 刻意讓 flow 名與內部節點名都叫 "echo"：這是新項目最自然會寫出來的形狀，也正是
# 重複發送 bug 的觸發條件。固定在這裡，回歸就會被擋下。

_ECHO_NODE_NAME = "echo"
_ECHO_FLOW_NAME = "echo"      # 與節點同名，刻意的，見上方說明


@text_reply_node
@implements(Checkpoint.STATE_MANAGEMENT)
async def _echo_node(state: ChatState) -> dict:
    last = state["messages"][-1]
    return {"messages": [AIMessage(content=f"echo: {last.content}")]}


def _build_echo_flow():
    builder = StateGraph(ChatState)
    builder.add_node(_ECHO_NODE_NAME, _echo_node)
    builder.add_edge(START, _ECHO_NODE_NAME)
    builder.add_edge(_ECHO_NODE_NAME, END)
    return builder.compile()


def _build_echo_agent(*, checkpointer, turn_interceptors=()) -> IntentRouter:
    """新項目的組裝點：只給 checkpointer，這個 agent 不需要 llm。"""
    return IntentRouter(
        flows={_ECHO_FLOW_NAME: _build_echo_flow()},
        default_flow=_ECHO_FLOW_NAME,
        checkpointer=checkpointer,
        confidence_threshold=0.5,
        turn_interceptors=turn_interceptors,
    )


# ── 測試 ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_echo_agent_runs_standalone():
    """共用層自足：只 import chat、注入 checkpointer，就能跑通一輪對話。"""
    agent = _build_echo_agent(checkpointer=MemorySaver())
    reply = await agent.chat(thread_id="conformance-1", message="你好")
    assert reply == "echo: 你好"


def test_running_echo_agent_loads_only_chat_and_contracts():
    """組出並跑完一個 echo agent，`dev.*` 底下只能載入 chat、contracts 與 prompts。

    prompts 是 v0.6.0 起 chat 的相依：kit 自己的提示詞從提示詞檔載入。它是葉節點
    （import-linter 的 prompts-is-leaf），這條要擋的 infra、eval、graphdoc 照擋。

    用 `sys.modules` 而不是 grep：grep 看不到透過 re-export、動態 import 或第三方
    轉手進來的依賴，這裡驗的是實際載入結果。

    **必須跑在獨立 subprocess 裡。** `sys.modules` 是整個 process 共用的，同一個
    pytest process 裡別的測試 import 過什麼，會讓這條變成「看執行順序決定紅綠」。
    """
    probe = textwrap.dedent(
        """
        import sys
        from langgraph.checkpoint.memory import MemorySaver
        sys.path.insert(0, %r)
        from test_chat_shared_layer_conformance import _build_echo_agent
        import asyncio
        agent = _build_echo_agent(checkpointer=MemorySaver())
        asyncio.run(agent.chat(thread_id="isolation", message="x"))
        allowed = ("dev.chat", "dev.contracts", "dev.prompts")
        leaked = sorted(
            m for m in sys.modules
            if m.startswith("dev.") and not m.startswith(allowed)
        )
        print("LEAKED:" + ",".join(leaked))
        """
    ) % str(pathlib.Path(__file__).parent)

    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, f"隔離探測失敗：\n{result.stderr[-2000:]}"
    line = next(ln for ln in result.stdout.splitlines() if ln.startswith("LEAKED:"))
    leaked = [m for m in line[len("LEAKED:"):].split(",") if m]
    assert leaked == [], f"chat 共用層載入了其他子套件：{leaked}"


@pytest.mark.asyncio
async def test_checkpointer_persists_history():
    """注入的 checkpointer 真的被用到：同一個 thread 第二輪看得到第一輪的訊息。"""
    agent = _build_echo_agent(checkpointer=MemorySaver())
    await agent.chat(thread_id="conformance-2", message="第一句")
    await agent.chat(thread_id="conformance-2", message="第二句")

    state = await agent.get_compiled_graph().aget_state(
        {"configurable": {"thread_id": "conformance-2"}}
    )
    # 兩輪 × (HumanMessage + AIMessage) = 4
    assert len(state.values["messages"]) == 4


@pytest.mark.asyncio
async def test_no_duplicate_text_when_flow_name_equals_node_name():
    """回歸：flow 名與其內部樣板回覆節點同名時，`event: text` 只能發一次。

    flow 以 subgraph 掛進 parent graph：subgraph 結束時發一次 `on_chain_end`（name =
    flow 名），內部節點結束時再發一次（name = 節點名）。只比對節點名的話，兩者同名
    時都命中 `text_reply_nodes`，同一段文字送兩次。不報錯、不掉東西，只能靠行為測試擋。

    這條同時是 `_is_inner_node_event()` 的哨兵。那個判別依賴 LangGraph 的
    `checkpoint_ns` metadata，屬於它沒承諾的內部細節；LangGraph 改行為的兩個方向
    （parent 事件也帶 ns → 發 2 次；內部節點不帶 ns → 發 0 次）都會讓這裡紅，
    所以不在建構期另加哨兵（那得真的跑一次 graph）。
    """
    agent = _build_echo_agent(checkpointer=MemorySaver())

    chunks = [
        ev async for ev in agent.astream_events(thread_id="conformance-3", message="只發一次")
        if ev["event"] == "text"
    ]
    assert len(chunks) == 1, (
        f"event: text 發了 {len(chunks)} 次，預期 1 次："
        f"flow 名與節點名同為 {_ECHO_FLOW_NAME!r} 時的重複發送回歸"
    )


# ── TurnInterceptor：每輪對話開始前、不受 active_flow 影響的前置攔截 ──────────

class _AlwaysTriggerInterceptor:
    """測試用假攔截器：無條件觸發，記錄被呼叫次數。"""

    def __init__(self, reply: str = "intercepted", *, clear_active_flow: bool = False):
        self.reply = reply
        self.clear_active_flow = clear_active_flow
        self.calls = 0

    async def check(self, state):
        self.calls += 1
        return InterceptResult(reply=self.reply, clear_active_flow=self.clear_active_flow)


class _NeverTriggerInterceptor:
    """測試用假攔截器：永遠不觸發。"""

    def __init__(self):
        self.calls = 0

    async def check(self, state):
        self.calls += 1
        return None


@pytest.mark.asyncio
async def test_turn_interceptor_short_circuits_reply():
    """攔截器觸發時，回覆是攔截器給的內容，不會進到 flow。"""
    interceptor = _AlwaysTriggerInterceptor(reply="這則訊息已轉交處理")
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(interceptor,))
    reply = await agent.chat(thread_id="intercept-1", message="哈囉")
    assert reply == "這則訊息已轉交處理"
    assert interceptor.calls == 1


@pytest.mark.asyncio
async def test_turn_interceptor_runs_even_during_active_flow():
    """🔑 active_flow 有值（多輪表單中途）時，攔截器一樣要跑，不能被
    `classify_intent_node` 的 sticky 邏輯吞掉。

    echo flow 自己不寫 active_flow，所以直接用 checkpointer 灌一個值進去，模擬
    「使用者正在填一個多輪表單」。
    """
    interceptor = _AlwaysTriggerInterceptor(reply="已攔截")
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(interceptor,))
    graph = agent.get_compiled_graph()
    config = {"configurable": {"thread_id": "intercept-active-flow"}}
    await graph.aupdate_state(config, {"active_flow": "echo"})

    reply = await agent.chat(thread_id="intercept-active-flow", message="要攔截的訊息")
    assert reply == "已攔截", (
        "active_flow 有值時攔截器沒有跑到：高風險訊息在表單中途被 sticky 邏輯當成填答吞掉"
    )
    assert interceptor.calls == 1


@pytest.mark.asyncio
async def test_turn_interceptor_default_does_not_clear_active_flow():
    """`clear_active_flow=False`（預設）：攔截後 active_flow 維持原樣，使用者事後可以
    回來繼續填。機制不預設「攔截等於中止表單」，那是領域策略。"""
    interceptor = _AlwaysTriggerInterceptor(reply="先處理這件事", clear_active_flow=False)
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(interceptor,))
    graph = agent.get_compiled_graph()
    config = {"configurable": {"thread_id": "intercept-keep-flow"}}
    await graph.aupdate_state(config, {"active_flow": "echo"})

    await agent.chat(thread_id="intercept-keep-flow", message="訊息")
    state = await graph.aget_state(config)
    assert state.values.get("active_flow") == "echo"


@pytest.mark.asyncio
async def test_turn_interceptor_can_clear_active_flow():
    """`clear_active_flow=True`：領域可以選擇讓攔截器中止正在填的表單。"""
    interceptor = _AlwaysTriggerInterceptor(reply="已轉真人接手", clear_active_flow=True)
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(interceptor,))
    graph = agent.get_compiled_graph()
    config = {"configurable": {"thread_id": "intercept-clear-flow"}}
    await graph.aupdate_state(config, {"active_flow": "echo"})

    await agent.chat(thread_id="intercept-clear-flow", message="訊息")
    state = await graph.aget_state(config)
    assert state.values.get("active_flow") is None


@pytest.mark.asyncio
async def test_turn_interceptor_first_match_wins():
    """依序呼叫，第一個觸發的獲勝，後面的不會被問到。"""
    first = _AlwaysTriggerInterceptor(reply="第一個攔截器")
    second = _AlwaysTriggerInterceptor(reply="第二個攔截器")
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(first, second))
    reply = await agent.chat(thread_id="intercept-sequence", message="哈囉")
    assert reply == "第一個攔截器"
    assert first.calls == 1
    assert second.calls == 0, "第一個已經觸發，第二個攔截器不該被問到"


@pytest.mark.asyncio
async def test_non_triggering_interceptor_falls_through_to_flow():
    """不觸發的攔截器被問過、回 None，回覆照常來自 flow。"""
    never = _NeverTriggerInterceptor()
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(never,))
    reply = await agent.chat(thread_id="intercept-none", message="哈囉")
    assert reply == "echo: 哈囉"
    assert never.calls == 1


@pytest.mark.asyncio
async def test_turn_interceptor_reply_is_emitted_as_stream_text():
    """🔑 回歸：`intercept_reply_node` 掛在 **parent graph** 上，不在任何 flow subgraph
    裡。只掃 flow 的 `@text_reply_node` 時，parent-level 宣告被靜默忽略，`event: text`
    永遠帶不出攔截器的回覆（`.chat()` 直接讀最後一則 message，不受影響）。"""
    interceptor = _AlwaysTriggerInterceptor(reply="求助資源在此")
    agent = _build_echo_agent(checkpointer=MemorySaver(), turn_interceptors=(interceptor,))
    texts = [
        ev async for ev in agent.astream_events(thread_id="intercept-sse", message="哈囉")
        if ev["event"] == "text"
    ]
    assert len(texts) == 1, f"預期恰好一次 event: text，實際 {len(texts)} 次"
    assert "求助資源在此" in texts[0]["data"]
