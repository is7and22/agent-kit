"""Flow builders：可組合的 subgraph 建構件（agent 與 tools 雙向的 ReAct 迴圈、固定回覆）。

每個 flow 是一個 subgraph，由 IntentRouter 依意圖分類結果選擇路由。這裡只有建構
機制，不含任何領域內容；唯一的內部依賴是共用的 `ChatState`。放在共用層，是為了
讓每個 agent 都能建自己的 ReAct subgraph，而不必跨領域 import 或複製一份。

Flow 標準介面：
    - name:               對應意圖分類的 flow name
    - description:        給分類器判斷用
    - build_subgraph():   回傳可作為節點掛進 parent graph 的 CompiledStateGraph
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from loguru import logger

from dev.chat.client_context import render_client_context
from dev.contracts.node_io import mark_node
from dev.chat.client_tools import parse_client_tools
from dev.chat.state import ChatState  # 共用 state schema（見下）
from dev.chat.declare import llm_reply_node, assert_collectable, text_reply_node
from dev.prompts import Prompt, RenderedPrompt


def build_react_subgraph(
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str | Prompt | RenderedPrompt,
    name_for_log: str = "flow",
):
    """建構標準 ReAct subgraph：agent ↔ tools 迴圈。

    子圖與父圖共用 ChatState schema（messages / intent / ... 由 add_messages reducer 合併）。

    `system_prompt` 給 `load_prompt()` 拿到的物件（沒有變數的 `Prompt`，或代入過的
    `RenderedPrompt`）時，每次模型呼叫的 trace metadata 帶 `prompt.name`、`prompt.sha`。
    給字串照舊可用，trace 不帶指紋。
    """
    builder = StateGraph(ChatState)
    _add_react_loop(
        builder,
        llm=llm,
        tools=tools,
        system_prompt=system_prompt,
        name_for_log=name_for_log,
        answered=END,
        client_tools=True,
        stream=True,
    )
    return builder.compile()   # subgraph 不掛 checkpointer（parent 已有）


def _add_react_loop(
    builder: StateGraph,
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str | Prompt | RenderedPrompt,
    name_for_log: str,
    answered: str,
    client_tools: bool,
    stream: bool,
    agent_name: str = "agent",
    tools_name: str = "tools",
) -> Callable[..., Any]:
    """在 `builder` 加上模型與工具兩個節點（預設名 `agent`、`tools`）與它們之間的邊，回傳模型節點函式。

    `build_react_subgraph` 與 `build_react_open_exit` 共用這一份：模型回答（沒有要呼叫
    伺服器工具）之後走到 `answered`，前者是 `END`，後者是呼叫端的後段節點。

    `client_tools=False` 時不綁用戶端宣告的工具：開放出口只准用建構時驗過唯讀的工具。模型若照歷史
    喊出不在伺服器工具裡的呼叫，從回覆裡拿掉：沒有人會執行它，留著會讓下一輪 provider 報錯。
    `stream=False` 時 `agent` 不貼 `@llm_reply_node`，模型 token 不串給使用者：開放出口的
    回答要先過後段節點才送出。
    """
    if isinstance(system_prompt, Prompt):
        system_prompt = system_prompt.render()   # 有變數沒代入就在建構時 raise，不等到第一輪
    trace_prompt = system_prompt if isinstance(system_prompt, RenderedPrompt) else None
    prompt_text: str = system_prompt.text if isinstance(system_prompt, RenderedPrompt) else system_prompt
    server_tools = list(tools)
    server_tool_names = {t.name for t in server_tools}
    llm_with_tools = llm.bind_tools(server_tools)

    async def agent_node(state: ChatState):
        msgs = list(state["messages"])
        if not msgs or not isinstance(msgs[0], SystemMessage):
            # 用戶端宣告的「使用者現在在看什麼」接在系統提示詞後面。
            #
            # **每一輪重新渲染**，不是建構時綁死：使用者會切換畫面，嵌入點也會
            # 掛載與卸載。沒有宣告時 `render_client_context` 回空字串，提示詞不變。
            #
            # 它是不可信輸入，渲染器刻意是純函式，見 `dev.chat.client_context`。
            extra = render_client_context(state.get("client_context"))
            prompt = f"{prompt_text}\n\n{extra}" if extra else prompt_text
            msgs = [SystemMessage(content=prompt)] + msgs

        # 用戶端宣告的工具**每一輪重新綁**，不是建構時綁死：嵌入點會掛載與卸載，
        # 這一輪有的工具下一輪可能沒有。綁在建構時會讓 LLM 呼叫一個已經沒有人
        # 執行的工具，症狀是「它說要做某件事然後沒下文」。
        #
        # 沒有用戶端工具時用建構時那一份（`llm_with_tools`）。
        client_decls = parse_client_tools(state.get("client_tools")) if client_tools else []
        turn_tools: list[BaseTool | dict] = [*server_tools, *client_decls]
        model = llm.bind_tools(turn_tools) if client_decls else llm_with_tools
        if trace_prompt is not None:
            model = trace_prompt.traced(model)

        response = await model.ainvoke(msgs)
        if not client_tools:
            response = _drop_unknown_calls(response, server_tool_names, name_for_log)
        calls = getattr(response, "tool_calls", []) or []  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
        logger.debug(
            f"[Flow:{name_for_log}] agent → tool_calls={len(calls)}"
            + (f" | client_tools={len(client_decls)}" if client_decls else "")
        )
        return {"messages": [response]}

    if stream:
        # 這個節點的 LLM 輸出**就是**要給使用者看的回覆，所以要宣告。沒宣告的話
        # `IntentRouter._stream` 的白名單會把它的 token 丟掉（fail closed，見
        # `declare/llm_reply.py`），症狀是 ReAct flow 完全不回話。
        llm_reply_node(agent_node)
    builder.add_node(agent_name, agent_node)
    builder.add_node(tools_name, ToolNode(list(tools)))
    def route_after_agent(state: ChatState):
        """agent 之後往哪走：**用戶端工具與伺服器工具要分開。**

        `tools_condition` 只看有沒有 tool_calls，有就一律進 `ToolNode`，而用戶端
        工具沒有 Python 實作（理由見 `dev.chat.client_tools`）。所以用戶端的呼叫
        讓這一輪**結束**，由 SSE 層翻成 AG-UI 的 `TOOL_CALL_*` 送給用戶端；用戶端
        執行完會帶著結果開**新的一輪**。

        同一則 AIMessage 裡兩種都有時先跑伺服器那邊：它在同一輪內完成，回到
        agent 之後 LLM 會重新要求用戶端那個呼叫。反過來會讓伺服器那個呼叫永遠
        沒有結果。
        """
        msgs = state.get("messages") or []
        last = msgs[-1] if msgs else None
        calls = getattr(last, "tool_calls", None) or []  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
        if not calls:
            return END
        names = {c.get("name") if isinstance(c, dict) else getattr(c, "name", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
                 for c in calls}
        return "tools" if (names & server_tool_names) else END

    builder.add_edge(START, agent_name)
    builder.add_conditional_edges(agent_name, route_after_agent, {"tools": tools_name, END: answered})
    builder.add_edge(tools_name, agent_name)
    return agent_node


def _drop_unknown_calls(response: Any, known: set[str], name_for_log: str) -> Any:
    """拿掉不在 `known` 裡的工具呼叫。都認得就原樣回傳。"""
    calls = getattr(response, "tool_calls", None) or []  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
    kept = [c for c in calls if c.get("name") in known]
    if len(kept) == len(calls) or not isinstance(response, AIMessage):
        return response
    dropped = sorted({str(c.get("name")) for c in calls} - known)
    logger.warning(f"[Flow:{name_for_log}] 模型呼叫了沒綁定的工具，已拿掉：{dropped}")
    kwargs = {k: v for k, v in response.additional_kwargs.items() if k != "tool_calls"}
    update: dict[str, Any] = {"tool_calls": kept, "additional_kwargs": kwargs}
    if isinstance(response.content, list):
        # 部分 provider 的呼叫同時放在 content 的 block 裡（`tool_use`、`function_call`），一併拿掉，
        # 不然下一輪 provider 會報「呼叫沒有對應的結果」
        gone = {c.get("id") for c in calls} - {c.get("id") for c in kept}
        update["content"] = [
            b for b in response.content
            if not (isinstance(b, dict) and b.get("type") in ("tool_use", "function_call")
                    and (b.get("id") in gone or b.get("call_id") in gone))
        ]
    return response.model_copy(update=update)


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
