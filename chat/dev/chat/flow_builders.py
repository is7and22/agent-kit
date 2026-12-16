"""Flow builders：可組合的 subgraph 建構件（create_agent 的 ReAct 迴圈、固定回覆）。

每個 flow 是一個 subgraph，由 IntentRouter 依意圖分類結果選擇路由。這裡只有建構
機制，不含任何領域內容；唯一的內部依賴是共用的 `ChatState`。放在共用層，是為了
讓每個 agent 都能建自己的 ReAct subgraph，而不必跨領域 import 或複製一份。

Flow 標準介面：
    - name:               對應意圖分類的 flow name
    - description:        給分類器判斷用
    - build_subgraph():   回傳可作為節點掛進 parent graph 的 CompiledStateGraph
"""
from __future__ import annotations

from collections.abc import Sequence

from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from loguru import logger

from dev.contracts.node_io import mark_node
from dev.chat.react_loop import build_react_loop
from dev.chat.state import ChatState  # 共用 state schema（見下）
from dev.chat.declare import assert_collectable, text_reply_node
from dev.prompts import Prompt, RenderedPrompt


def build_react_subgraph(
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str | Prompt | RenderedPrompt,
    name_for_log: str = "flow",
    middleware: Sequence[AgentMiddleware] = (),
):
    """建構標準 ReAct subgraph：LangChain `create_agent` 的模型 ⇄ 工具迴圈加 kit 的治理層。

    節點：`model`（模型）、`tools`（伺服器工具）、`kit_loop.after_model`、`kit_loop.after_agent`
    （kit 的 middleware，見 `dev.chat.react_loop`），加上 `middleware=` 裡每個 middleware 的 hook 節點
    （`<名字>.before_model` 這類）。子圖與父圖共用 `ChatState` 的欄位。

    `system_prompt` 給 `load_prompt()` 拿到的物件（沒有變數的 `Prompt`，或代入過的
    `RenderedPrompt`）時，每次模型呼叫的 trace metadata 帶 `prompt.name`、`prompt.sha`。
    給字串照舊可用，trace 不帶指紋。

    `middleware`：LangChain 的 `AgentMiddleware`，原樣掛上（例 `ModelCallLimitMiddleware`、
    `SummarizationMiddleware`）。kit 不預設任何上限或裁剪。上限類 middleware 撞到時不丟錯：
    kit 用已有的結果做一次不綁工具的收尾呼叫當回答。
    """
    return build_react_loop(
        llm=llm,
        tools=tools,
        system_prompt=system_prompt,
        middleware=middleware,
        client_tools=True,
        stream=True,
        name_for_log=name_for_log,
    )   # subgraph 不掛 checkpointer（parent 已有）


def build_static_reply_subgraph(reply: str, *, label: str, name_for_log: str = "static", phase: str | None = None):
    """建構固定回覆 subgraph（不呼叫 LLM），例如閒聊拒絕或「尚未提供」佔位。

    `reply` 節點帶 `@text_reply_node`：它沒有 LLM token stream，回覆要靠 SSE 層
    在 `on_chain_end` 時手動發出（見 `declare/text_reply.py`）。編譯後立刻用
    `assert_collectable()` 自我驗證這個宣告收得到：這裡是每次組 agent 必經之路，
    當哨兵最划算。

    `label`：必填，流程圖上這個 flow 的短標籤（與 `@node_io(label=…)` 同一個屬性）。
    `phase`：選填，流程圖分組用的階段（與 `@node_io(phase=…)` 同一個屬性）。
    """
    if not (label or "").strip():
        raise ValueError("build_static_reply_subgraph(label=…) 必填：流程圖的節點標籤直接用它")

    @text_reply_node
    async def reply_node(state: ChatState):
        logger.debug(f"[Flow:{name_for_log}] static reply")
        return {"messages": [AIMessage(content=reply)]}

    mark_node(reply_node, label=label, phase=phase or "")
    builder = StateGraph(ChatState)
    builder.add_node("reply", reply_node)
    builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    compiled = builder.compile()
    assert_collectable(compiled, "reply")
    return compiled
