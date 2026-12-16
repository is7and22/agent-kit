"""外層圖的上下文管理：輪與輪之間的對話摘要、整段對話上限。

上下文管理分兩層：

| 層 | 管什麼 | 改不改存起來的對話 | 掛在哪 |
|---|---|---|---|
| 外層（對話狀態所在的那一層） | 對話摘要、整段對話上限 | 改：摘要換掉較早的前文，存回外層的對話 | 本模組的 `ThreadContext` |
| 子圖（ReAct 迴圈） | 同一輪裡只改這次送給模型的內容（例 `ContextEditingMiddleware`） | 不改 | `build_react_subgraph(middleware=...)` |

摘要放外層，因為子圖裡刪不掉外層的前文：子圖的 `RemoveMessage` 只刪子圖自己的 state，
外層的對話照舊（`dev.chat.react_loop` 在建構時擋這種掛法）。整段上限的計數也放外層 state：
子圖的 state 每輪從頭算。

## 用法

```python
context = ThreadContext(
    summarization=SummarizationMiddleware(model=llm, trigger=("tokens", 4000), keep=("messages", 20)),
    turn_limit=ThreadTurnLimit(max_turns=200, reply="這段對話太長了，請開一段新的對話"),
)
IntentRouter(..., thread_context=context)          # IntentRouter：掛在最前面
entry = context.add_to(builder, then="first_node")  # 自組的外層圖：自己接 START → entry
builder.add_edge(START, entry)
```

kit 不設任何預設的上限或摘要門檻：兩樣都要呼叫端給。

## 節點

| 節點 | 做什麼 | 起作用時 |
|---|---|---|
| `ThreadTurnLimit.before_agent` | 數這段對話問了幾題（外層 state 的 `thread_turns`，跨輪保留），到上限就回 `reply` 結束這一輪 | 結果 `thread_limit_reached`（領域層「這段對話已到上限」），outcome 記 `limit_reached` |
| `SummarizationMiddleware.before_agent` | 呼叫端給的 `SummarizationMiddleware` 判斷要不要摘要；要就把較早的前文換成一則摘要，存回外層的對話 | 結果 `context_trimmed` |

節點名是 middleware 的形狀（`<名字>.<hook>`），所以 manifest 與 graphdoc 當框架節點（技術層、
不必在標籤檔宣告），結果種類由 `dev.chat.react_loop.middleware_effect` 判斷。

摘要只摘這一輪之前的對話：這一輪從最後一則使用者訊息算起（含前端工具執行完帶回來的結果），
原樣接在摘要與保留的訊息後面。不這樣切的話，門檻設小時剛問的題會被一起摘掉，下一步接不上，
也不會有錯誤訊息。

只算使用者送出的提問：這一輪的最後一則是使用者訊息、而且不是 agent 主動開場（`agent_initiated`）。
沒有使用者訊息的 run（進頁開場、前端工具執行完帶結果回來）不計數、也不擋；interrupt 之後的 resume
不從頭跑，本來就不經過這裡。

重新載入對話時，摘要之前的訊息不會回到畫面：外層存的對話已經換成摘要，`ThreadHistoryReader`
也不把摘要訊息送給前端。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, cast

from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph import END, StateGraph
from loguru import logger

from dev.chat.declare import text_reply_node
from dev.chat.react_loop import LIMIT_MARK, THREAD_LIMIT_REACHED
from dev.contracts.node_io import mark_node, route_labels

#: 外層 state 裡整段對話問過幾題，與這一輪撞到上限沒有（`dev.chat.state.ChatState` 有這兩個欄位；自組的外層圖要自己宣告）
THREAD_TURNS = "thread_turns"
THREAD_LIMIT_HIT = "thread_limit_hit"
#: 外層節點的 hook 名：在進子圖（agent）之前
_HOOK = "before_agent"
#: 整段上限節點的名字與節點名
TURN_LIMIT = "ThreadTurnLimit"
TURN_LIMIT_NODE = f"{TURN_LIMIT}.{_HOOK}"
#: 整段上限節點的路由鍵
_HIT, _WITHIN = "limit_reached", "within_limit"
#: `SummarizationMiddleware` 產生的摘要訊息帶的標記（`additional_kwargs["lc_source"]`）
SUMMARY_SOURCE = "summarization"


class ThreadTurnLimit:
    """整段對話的上限：這段對話跑過 `max_turns` 輪之後，每一輪都只回 `reply`，不進子圖。

    `reply` 是給使用者看的那一句，由項目給（用語、語言都是項目的事）。
    """

    def __init__(self, *, max_turns: int, reply: str) -> None:
        if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
            raise ValueError(f"max_turns 要是大於 0 的整數，收到 {max_turns!r}")
        if not reply.strip():
            raise ValueError("reply 不可空白：撞到上限時使用者要看到一句話")
        self.max_turns = max_turns
        self.reply = reply

    @property
    def name(self) -> str:
        return TURN_LIMIT


def is_summary(message: Any) -> bool:
    """`SummarizationMiddleware` 產生的摘要訊息（身分是使用者訊息，但不是使用者說的）。"""
    kwargs = getattr(message, "additional_kwargs", None) or {}  # 動態取值：LangChain 的 message 可能是 dict 或物件
    return isinstance(message, HumanMessage) and kwargs.get("lc_source") == SUMMARY_SOURCE


def turn_start(messages: Sequence[AnyMessage]) -> int:
    """這一輪從哪一則開始：最後一則使用者訊息（摘要訊息不算）。沒有就回 `len(messages)`。"""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], HumanMessage) and not is_summary(messages[i]):
            return i
    return len(messages)


def _is_question(state: dict[str, Any]) -> bool:
    """這一輪是使用者送出的提問：不是 agent 主動開場，最後一則是使用者訊息（摘要訊息不算）。"""
    if state.get("agent_initiated"):
        return False
    messages = state.get("messages") or []
    return bool(messages) and isinstance(messages[-1], HumanMessage) and not is_summary(messages[-1])


def _summary_node_name(summarization: SummarizationMiddleware) -> str:
    return f"{summarization.name}.{_HOOK}"


def _turn_limit_node(limit: ThreadTurnLimit) -> Callable[..., Any]:
    @text_reply_node
    async def thread_turn_limit(state: dict[str, Any]) -> dict[str, Any]:
        if not _is_question(state):
            return {THREAD_LIMIT_HIT: False}
        used = int(state.get(THREAD_TURNS) or 0)
        if used < limit.max_turns:
            return {THREAD_TURNS: used + 1, THREAD_LIMIT_HIT: False}
        logger.info(f"[ThreadContext] 整段對話到上限（{limit.max_turns} 題），這一輪只回收尾句")
        reply = AIMessage(content=limit.reply, response_metadata={LIMIT_MARK: THREAD_LIMIT_REACHED})
        return {THREAD_LIMIT_HIT: True, "messages": [reply]}

    mark_node(thread_turn_limit, label="整段對話上限", phase="入口")
    return thread_turn_limit


def _turn_limit_route(limit: ThreadTurnLimit) -> Callable[..., str]:
    @route_labels({_HIT: "整段對話到上限，回收尾句", _WITHIN: "還沒到上限"})
    def route_after_thread_turn_limit(state: dict[str, Any]) -> str:
        # 上限節點每輪都寫這個欄位，所以讀到的一定是這一輪的
        return _HIT if state.get(THREAD_LIMIT_HIT) else _WITHIN

    return route_after_thread_turn_limit


def _summary_node(summarization: SummarizationMiddleware) -> Callable[..., Any]:
    async def summarize_thread(state: dict[str, Any]) -> dict[str, Any]:
        messages = list(state.get("messages") or [])
        start = turn_start(messages)
        history, current = messages[:start], messages[start:]
        if not history:
            return {}
        # SummarizationMiddleware 的 before_model 不讀 runtime；只給它這一輪之前的對話
        update = await summarization.abefore_model(cast(Any, {"messages": history}), cast(Any, None))
        if not update or not update.get("messages"):
            return {}
        replaced = list(update["messages"])
        logger.info(
            f"[ThreadContext] 前文摘要：{len(history)} 則 → {len(replaced) - 1} 則，這一輪的 {len(current)} 則原樣保留"
        )
        # 第一則是 RemoveMessage(REMOVE_ALL)：外層 add_messages 把前文整段換掉，這一輪的接在後面
        return {"messages": [*replaced, *current]}

    mark_node(summarize_thread, label="對話摘要", phase="入口",
              personal_data="把這一輪之前的對話送給摘要用的 LLM")
    return summarize_thread


class ThreadContext:
    """外層圖的上下文管理掛點。見模組 docstring。"""

    def __init__(
        self,
        *,
        summarization: SummarizationMiddleware | None = None,
        turn_limit: ThreadTurnLimit | None = None,
    ) -> None:
        if summarization is not None and not isinstance(summarization, SummarizationMiddleware):
            raise TypeError(f"summarization 要是 SummarizationMiddleware，收到 {type(summarization).__name__}")
        if turn_limit is not None and not isinstance(turn_limit, ThreadTurnLimit):
            raise TypeError(f"turn_limit 要是 ThreadTurnLimit，收到 {type(turn_limit).__name__}")
        self.summarization = summarization
        self.turn_limit = turn_limit

    def node_names(self) -> list[str]:
        """會加進外層圖的節點名，依執行順序。"""
        names = [TURN_LIMIT_NODE] if self.turn_limit is not None else []
        if self.summarization is not None:
            names.append(_summary_node_name(self.summarization))
        return names

    def add_to(self, builder: StateGraph, *, then: str) -> str:
        """把節點加進 `builder`，接到 `then`；回第一個節點名（沒掛任何東西就回 `then`）。

        呼叫端自己接 `START → 回傳的節點名`。整段上限撞到時直接到 `END`。
        """
        channels = getattr(builder, "channels", {})  # 動態取值：StateGraph 的 channel 表
        if "messages" not in channels:
            raise ValueError("外層圖的 state 要有 messages")
        missing = [k for k in (THREAD_TURNS, THREAD_LIMIT_HIT) if k not in channels]
        if self.turn_limit is not None and missing:
            raise ValueError(
                f"整段對話上限的計數要存在外層 state：state schema 加 `{THREAD_TURNS}: int | None`、"
                f"`{THREAD_LIMIT_HIT}: bool | None`（`dev.chat.state.ChatState` 已有），缺 {missing}。"
                "沒有它計數每輪歸零，上限永遠撞不到"
            )
        entry = then
        if self.summarization is not None:
            name = _summary_node_name(self.summarization)
            builder.add_node(name, _summary_node(self.summarization))
            builder.add_edge(name, entry)
            entry = name
        if self.turn_limit is not None:
            builder.add_node(TURN_LIMIT_NODE, _turn_limit_node(self.turn_limit))
            builder.add_conditional_edges(
                TURN_LIMIT_NODE, _turn_limit_route(self.turn_limit), {_HIT: END, _WITHIN: entry}
            )
            entry = TURN_LIMIT_NODE
        return entry


__all__ = [
    "SUMMARY_SOURCE",
    "THREAD_LIMIT_HIT",
    "THREAD_TURNS",
    "TURN_LIMIT",
    "TURN_LIMIT_NODE",
    "ThreadContext",
    "ThreadTurnLimit",
    "is_summary",
    "turn_start",
]
