"""Routing 的開放出口：分流認不出的問題，由模型從唯讀工具裡自己挑著答。

用 `IntentRouter` 的 agent，已知用途走固定流程；一句問兩件事、不在已知用途內的問題，
沒有出口就只能硬塞進某個流程或回「不支援」。開放出口把這類問題交給一個 ReAct 迴圈，
但守三個條件：

1. **工具只能唯讀。** 每個工具都要宣告唯讀，沒宣告或宣告不是唯讀就在建構時丟
   `NotReadOnlyToolError`。只看宣告，不看名稱或描述：叫 `get_*` 的工具照樣可能寫入。
   用戶端宣告的工具（`client_tools`）不綁：那些在建構時驗不到；模型照歷史喊出的未綁定呼叫會被拿掉
2. **回答先過後段檢查才送出。** 模型 token 不串給使用者：迴圈裡的模型呼叫帶 `nostream` 標籤
   （`IntentRouter` 的白名單見到就丟，同名的模型節點在別的 flow 有宣告也一樣），後段節點跑完後
   由出口自帶的 `exit_reply`（`@text_reply_node`）送出最終文字。串流的話使用者在後段檢查之前就
   收到原文，遮蔽、引用檢查都來不及。後段節點改寫回答要用同一個 id 取代；用新 id 另加一則，
   原文會留在對話歷史，`exit_reply` 發現就丟錯，不送出
3. **紀錄看得出這一輪走了出口。** 模型節點帶開放出口宣告，`build_manifest` 把它寫成
   `metadata.open_exit: true`；它是圖節點，所以出現在步驟事件與 `timing.nodes`

迴圈是 LangChain `create_agent`（見 `dev.chat.react_loop`），後段節點與 `exit_reply` 接在它的
結束之後，整張是同一層圖：

    START → [middleware 的 before_* 節點] → model ⇄ tools
              ↓ 回答了（沒有要呼叫工具），或撞到上限（kit_loop.after_agent 收尾）
            kit_loop.after_agent → after[0] → after[1] → … → exit_reply → END

`exit_reply` 的名字刻意不用 `reply` 這類常見名字：`IntentRouter` 的回覆白名單只認節點名、跨 flow
取聯集，別的 flow 有同名的回覆節點時會互相干擾。`IntentRouter` 建構時另外用
`assert_open_exit_names_isolated` 擋後段節點撞名。

用法（接在 `IntentRouter` 的 `default_flow`）：

    open_exit = build_react_open_exit(
        llm=llm,
        tools=[lookup_tool],                  # 每個都要宣告唯讀
        system_prompt=load_prompt("open_exit.system", PROMPTS),
        after=[("redact", redact_node)],      # 必填；真的沒有後段檢查要寫 after=()
        middleware=[ModelCallLimitMiddleware(run_limit=5)],   # 選填；kit 不預設上限
    )
    router = IntentRouter(flows={..., "open": open_exit}, default_flow="open", ...)
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END
from loguru import logger

from dev.chat.declare._node_markers import _subgraph_of, collect_marked_nodes
from dev.chat.declare import (
    Effect,
    assert_collectable,
    collect_llm_reply_nodes,
    collect_text_reply_nodes,
    text_reply_node,
)
from dev.chat.react_loop import KIT_AFTER_AGENT, MODEL_NODE, build_react_loop, model_function
from dev.chat.react_loop import TOOLS_NODE as LOOP_TOOLS_NODE
from dev.chat.state import ChatState
from dev.prompts import Prompt, RenderedPrompt

#: 節點函式上的開放出口宣告，`dev.manifest.build_manifest` 讀它寫成 `metadata.open_exit`。
#: 值與 `dev.manifest.OPEN_EXIT_MARKER` 相同（有測試對）；不從那裡 import：跑一般 agent 時
#: chat 不載入 dev.manifest（`test_chat_shared_layer_conformance`）
OPEN_EXIT_MARKER = "__open_exit__"

#: 出口的模型與工具節點（create_agent 的節點名）。舊版是 `exit_agent`、`exit_tools`
AGENT_NODE = MODEL_NODE
TOOLS_NODE = LOOP_TOOLS_NODE
REPLY_NODE = "exit_reply"
#: 迴圈裡會呼叫模型、且呼叫帶 `nostream` 標籤的節點：token 白名單同名也不放行
_NOSTREAM_NODES = frozenset({MODEL_NODE, KIT_AFTER_AGENT})
#: 出口自己用的節點名，`after` 不得重名（迴圈的節點名另外在建構時比對）
RESERVED_NODES = frozenset({REPLY_NODE})

#: MCP 工具的唯讀宣告（MCP 規格的 `ToolAnnotations.readOnlyHint`）。
#: `langchain-mcp-adapters` 把工具的 annotations 放進 `BaseTool.metadata`
MCP_READ_ONLY_HINT = "readOnlyHint"
#: 本 kit 的副作用宣告（`@domain_tool(effect=…)` 寫進 `BaseTool.metadata`）
KIT_EFFECT = "effect"

_HOW_TO_FIX = (
    "唯讀要宣告在工具上：本 kit 的工具用 `@domain_tool(effect=Effect.READ)`；"
    "MCP 工具由伺服器在工具的 annotations 寫 `readOnlyHint: true`。"
    "會寫入的工具不能放進開放出口，改走固定流程"
)


class NotReadOnlyToolError(ValueError):
    """開放出口拿到沒宣告唯讀、或宣告會寫入的工具。`tools` 是有問題的工具名與原因。"""

    def __init__(self, problems: Mapping[str, str]) -> None:
        self.tools = dict(problems)
        listed = "；".join(f"`{name}`：{why}" for name, why in self.tools.items())
        super().__init__(f"開放出口只收宣告唯讀的工具，這些不行：{listed}。{_HOW_TO_FIX}")


def _tool_name(tool: object) -> str:
    name = getattr(tool, "name", None)  # 動態取值：BaseTool 以外的東西也可能被傳進來
    return str(name) if name else repr(tool)


def read_only_problem(tool: object) -> str | None:
    """這個工具為什麼不能放進開放出口；可以就回 None。

    認兩種宣告：`metadata["effect"]`（本 kit）與 `metadata["readOnlyHint"]`（MCP）。
    任何一種說不是唯讀就不行（兩種都寫而互相矛盾也不行）；兩種都沒寫也不行（fail closed）。
    """
    if not isinstance(tool, BaseTool):
        return f"不是 BaseTool（{type(tool).__name__}），讀不到宣告"
    meta = tool.metadata or {}
    declared = False
    if KIT_EFFECT in meta:
        declared = True
        effect = meta[KIT_EFFECT]
        if effect != Effect.READ.value:
            return f"宣告 effect={effect!r}，不是 {Effect.READ.value!r}"
    if MCP_READ_ONLY_HINT in meta:
        declared = True
        hint = meta[MCP_READ_ONLY_HINT]
        if hint is not True:
            return f"宣告 {MCP_READ_ONLY_HINT}={hint!r}，不是 True"
    if not declared:
        return f"沒有宣告唯讀（metadata 沒有 {KIT_EFFECT!r} 也沒有 {MCP_READ_ONLY_HINT!r}）"
    return None


def assert_read_only_tools(tools: Sequence[object]) -> None:
    """每個工具都宣告唯讀才過；否則丟 `NotReadOnlyToolError`，一次列出全部有問題的工具。"""
    problems = {_tool_name(t): why for t in tools if (why := read_only_problem(t)) is not None}
    if problems:
        raise NotReadOnlyToolError(problems)


def build_react_open_exit(
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str | Prompt | RenderedPrompt,
    after: Sequence[tuple[str, Callable[..., Any] | Any]],
    name_for_log: str = "open_exit",
    middleware: Sequence[AgentMiddleware] = (),
):
    """建構開放出口 subgraph。三個條件與圖的形狀見模組 docstring。

    `middleware`：LangChain 的 `AgentMiddleware`，原樣掛在迴圈上。上限類 middleware 撞到時
    不丟錯：kit 用已有的結果做一次不綁工具的收尾呼叫，這個回答照樣先跑 `after` 再送。

    `after`：模型回答之後依序要跑的節點（名稱, 節點），例如遮蔽、引用檢查。必填、沒有預設：
    真的不要後段檢查，寫 `after=()` 讓讀程式的人看得到這個決定。後段節點要改回答，就回傳
    同一個 `id` 的 `AIMessage`（`add_messages` 依 id 取代）；送給使用者的是最後一則
    `AIMessage`。後段節點不得自己宣告成回覆節點（`@text_reply_node`、`@llm_reply_node`），
    送出由出口的 `exit_reply` 負責，否則使用者會收到兩份或收到未經檢查的原文。
    """
    assert_read_only_tools(tools)
    steps = list(after)
    names = [name for name, _ in steps]
    bad = sorted({n for n in names if not isinstance(n, str) or not n.strip() or n in RESERVED_NODES})
    if bad:
        raise ValueError(f"after 的節點名 {bad} 不能用：要是非空字串，且不能是出口自己用的 {sorted(RESERVED_NODES)}")
    duplicated = sorted({n for n in names if names.count(n) > 1})
    if duplicated:
        raise ValueError(f"after 的節點名重複：{duplicated}")
    if not steps:
        logger.info(f"[Flow:{name_for_log}] 開放出口沒有後段檢查（after=()）")

    loop = build_react_loop(
        llm=llm,
        tools=tools,
        system_prompt=system_prompt,
        middleware=middleware,
        client_tools=False,
        stream=False,
        name_for_log=name_for_log,
    )
    setattr(model_function(loop), OPEN_EXIT_MARKER, True)
    builder = loop.builder
    # create_agent 已經編譯過一次（那份不用）；不重設的話 LangGraph 對之後的 add_node／add_edge 發警告
    builder.compiled = False
    taken = sorted(set(names) & set(builder.nodes))
    if taken:
        raise ValueError(f"after 的節點名 {taken} 跟迴圈的節點撞名，換個名字")
    # 迴圈的結束（kit_loop.after_agent → END）改接到後段的第一個節點
    first = names[0] if names else REPLY_NODE
    builder.edges.discard((KIT_AFTER_AGENT, END))
    builder.add_edge(KIT_AFTER_AGENT, first)

    for name, node in steps:
        builder.add_node(name, node)
    for src, dst in zip(names, [*names[1:], REPLY_NODE]):
        builder.add_edge(src, dst)

    @text_reply_node
    async def reply_node(state: ChatState):
        """送出最後一則 AIMessage（已過後段節點）。回傳同一則訊息，state 不變。"""
        answers = _answers_this_turn(state.get("messages") or [])
        if len(answers) > 1:
            raise RuntimeError(
                f"開放出口這一輪有 {len(answers)} 則回答：後段節點改寫回答要回傳同一個 id 的 AIMessage，"
                "另加一則會讓未經檢查的原文留在對話歷史"
            )
        return {"messages": answers} if answers else {}

    builder.add_node(REPLY_NODE, reply_node)
    builder.add_edge(REPLY_NODE, END)
    compiled = builder.compile()   # subgraph 不掛 checkpointer（parent 已有）

    assert_collectable(compiled, REPLY_NODE)
    streamed = collect_llm_reply_nodes(compiled, recursive=True)
    texted = collect_text_reply_nodes(compiled, recursive=True) - {REPLY_NODE}
    if streamed or texted:
        raise ValueError(
            f"after 裡有節點宣告成回覆節點（串流：{sorted(streamed)}；樣板：{sorted(texted)}）。"
            f"開放出口的回答由 {REPLY_NODE} 在後段節點之後送出，後段節點自己送會讓使用者收到兩份或未經檢查的原文"
        )
    return compiled


def _answers_this_turn(messages: Sequence[Any]) -> list[AIMessage]:
    """最後一則 HumanMessage 之後、沒有工具呼叫的 AIMessage：模型的回答（與後段節點另加的）。"""
    out: list[AIMessage] = []
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        if isinstance(msg, AIMessage) and not msg.tool_calls:
            out.append(msg)
    return out[::-1]


def _node_names(graph: Any) -> set[str]:
    """圖裡每個節點名，含子圖內的（`__start__` 這類內部節點除外）。"""
    names: set[str] = set()
    for name, node in (getattr(graph, "nodes", None) or {}).items():  # 動態取值：LangGraph 內部結構
        if name.startswith("__"):
            continue
        names.add(name)
        names |= _node_names(_subgraph_of(node))
    return names


def assert_open_exit_names_isolated(flows: Mapping[str, Any]) -> None:
    """開放出口的節點名不得與別的 flow 的回覆節點同名，否則丟 `ValueError`。

    `IntentRouter._stream` 的回覆白名單只認節點名、跨 flow 取聯集：別的 flow 有個叫 `redact`
    的 `@llm_reply_node`，出口的後段節點也叫 `redact`，它裡面的模型 token 就會被送出去。
    `IntentRouter` 建構時呼叫。
    """
    for exit_name, exit_flow in flows.items():
        if not collect_marked_nodes(exit_flow, OPEN_EXIT_MARKER, recursive=True):
            continue
        own = _node_names(exit_flow) - {REPLY_NODE}
        for other_name, other in flows.items():
            if other_name == exit_name:
                continue
            # 模型 token：迴圈的模型呼叫帶 nostream 標籤，白名單見到就丟，同名不算撞
            streamed = (own - _NOSTREAM_NODES) & collect_llm_reply_nodes(other, recursive=True)
            texted = own & collect_text_reply_nodes(other, recursive=True)
            clash = sorted(streamed | texted)
            if clash:
                raise ValueError(
                    f"開放出口 {exit_name!r} 的節點 {clash} 與 flow {other_name!r} 的回覆節點同名。"
                    "回覆白名單只認節點名，出口未經檢查的內容會被送出；把出口 after 的節點改名"
                )


__all__ = [
    "AGENT_NODE",
    "OPEN_EXIT_MARKER",
    "REPLY_NODE",
    "TOOLS_NODE",
    "assert_open_exit_names_isolated",
    "MCP_READ_ONLY_HINT",
    "RESERVED_NODES",
    "NotReadOnlyToolError",
    "assert_read_only_tools",
    "build_react_open_exit",
    "read_only_problem",
]
