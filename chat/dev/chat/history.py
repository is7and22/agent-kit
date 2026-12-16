"""對話歷史的唯讀讀取：從 checkpointer 讀，不碰 graph。

## 為什麼需要它

agent 每一輪只帶 `thread_id` 執行，訊息存在 checkpointer 裡；前端重新打開對話時
要有一條路把歷史讀出來，否則畫面上只剩這次連線之後的訊息。

## 唯讀是結構上保證的，不是靠記得

建構子**只收 checkpointer**，不收 graph、runner 或任何 service，所以它沒有辦法
觸發圖的執行或寫入。讀取路徑順手觸發寫入（例如 resolve-or-create）是很難發現的
一類錯誤：沒有顯式的 `save()`，grep 與 mock 都看不到。測試盯著建構子參數，有人為了
多回一個欄位而注入 runner 的那一刻就會紅。

## 它不解讀領域語意

`form_slots` 原樣回傳，不在這裡判斷「哪個決定已經回答過」。那是領域知識，由
呼叫端注入對應的解讀函式。
"""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
    from langgraph.checkpoint.base import BaseCheckpointSaver

# 刻意寫死，不 import `langgraph.constants.INTERRUPT`：那個常數在 LangGraph 1.0 已標
# deprecated 並轉為私有，之後會移除。
#
# 寫死的代價由測試承擔：有一支測試用真的 interrupt 跑出 pending write 再比對這個值，
# LangGraph 改了通道名就會紅。這裡需要守，因為名字不符時不會報錯，只會回
# `pendingInterrupt: None`，畫面上那張卡片就靜默不見。
INTERRUPT_CHANNEL = "__interrupt__"

MESSAGES_CHANNEL = "messages"
FORM_SLOTS_CHANNEL = "form_slots"


class ThreadHistoryReader:
    """從 checkpointer 讀一個 thread 的對話歷史。唯讀。"""

    def __init__(self, checkpointer: "BaseCheckpointSaver") -> None:
        """只收 checkpointer。**不要加參數**，見模組 docstring 的唯讀保證。"""
        self._checkpointer = checkpointer

    async def read(self, thread_id: str) -> dict:
        """回傳 `{messages, formSlots, pendingInterrupt}`。

        `messages` 的 `id` 是 checkpointer 裡的穩定 id（LangChain 訊息自帶），不是
        串流那側每次執行另造的 `message_id`。前端用它當 React key 與去重鍵。

        thread 不存在時回空的結果而不是錯誤：新開的對話還沒有 checkpoint，那是
        正常狀態。
        """
        config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        tup = await self._checkpointer.aget_tuple(config)
        if tup is None:
            return {"messages": [], "formSlots": {}, "pendingInterrupt": None}

        values = (tup.checkpoint or {}).get("channel_values", {}) or {}
        return {
            "messages": _as_wire_messages(values.get(MESSAGES_CHANNEL) or []),
            "formSlots": values.get(FORM_SLOTS_CHANNEL) or {},
            "pendingInterrupt": _pending_interrupt(tup.pending_writes),
        }


def _as_wire_messages(messages: list) -> list[dict]:
    """LangChain 訊息 → 線上形狀。

    `index` 不是多餘的：前端不該依賴陣列順序，排序鍵由後端給。
    """
    out = []
    for i, m in enumerate(messages):
        role = _role_of(m)
        if role is None or _is_summary(m):
            continue    # 工具訊息、外層對話摘要（身分是使用者訊息，但不是使用者說的）不給使用者看，不送
        out.append({
            "id": getattr(m, "id", None) or f"idx-{i}",  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
            "role": role,
            "content": _text_of(m),
            "index": i,
        })
    return out


def _is_summary(message: Any) -> bool:
    """`dev.chat.thread_context` 掛的 `SummarizationMiddleware` 換進來的摘要訊息。"""
    kwargs = getattr(message, "additional_kwargs", None) or {}  # 動態取值：LangChain 的 message 可能是 dict 或物件
    return getattr(message, "type", None) == "human" and kwargs.get("lc_source") == "summarization"  # 動態取值：同上


def _role_of(message: Any) -> str | None:
    """只認人與助理兩種。其餘回 `None` 代表不送給前端。

    用 `type` 屬性而不是 `isinstance`：LangChain 的訊息類別在不同版本換過模組路徑，
    而 `type` 是它自己的穩定契約（`"human"` / `"ai"` / `"tool"` / `"system"`）。
    """
    t = getattr(message, "type", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
    if t == "human":
        return "user"
    if t == "ai":
        return "assistant"
    return None


def _text_of(message: Any) -> str:
    """取文字。`content` 可能是字串，也可能是 LangChain 的多段內容清單。"""
    content = getattr(message, "content", "")  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)


def _pending_interrupt(pending_writes: list | None) -> object | None:   # payload 原樣轉給前端，形狀由各 flow 的 interrupt() 決定
    """還在等回答的那個中斷。沒有就回 `None`。

    `pending_writes` 的每一筆是 `(task_id, channel, value)`。
    """
    for write in pending_writes or []:
        if len(write) >= 3 and write[1] == INTERRUPT_CHANNEL:
            value = write[2]
            # LangGraph 把 interrupt 包成 tuple/list；取第一個的 payload。
            if isinstance(value, (list, tuple)) and value:
                first = value[0]
                payload = getattr(first, "value", None)  # 動態取值：LangGraph 內部結構，型別上是聯集
                return payload if payload is not None else None
            return value
    return None
