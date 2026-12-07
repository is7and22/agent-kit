"""TurnInterceptor：每輪對話開始前、不受 `active_flow` 影響的前置攔截機制。

高風險訊息的攔截不能做成一個 intent：`active_flow` 有值時分類走 sticky，使用者在
填表單中途說出的高風險訊號會被當成填答吞掉。正確形狀是每一輪都跑、不受
`active_flow` 影響的前置攔截。機制在共用層，策略（詞表、分級、通知誰）由呼叫端
注入，跟 `IntentClassifier` Protocol 同一種分工。

## 分工

`TurnInterceptor.check()` 只回答「這輪要不要攔截、攔截的話回什麼」，不知道
`active_flow`／`form_slots` 是哪個 flow 的資料；它在 `classify_intent` 之前跑。
攔截後要不要清掉 `active_flow`（強制離開表單，或保留讓使用者事後繼續填）是領域
策略，由 `InterceptResult.clear_active_flow` 讓呼叫端決定。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from dev.chat.state import ChatState


@dataclass(frozen=True)
class InterceptResult:
    reply: str
    # 預設 False：不動 active_flow，使用者原本在填的表單維持原樣，事後可以繼續填。
    # 攔截之後要不要強制中止表單是領域判斷（例如轉真人接手），不是機制的預設值。
    clear_active_flow: bool = False
    # 攔截器想順便寫進 state 的其他 key（例如記一筆標記進 `form_slots`）。機制原樣
    # 併進 `intercept_turn_node` 回傳的 dict，不解讀、不驗證；內容語意由策略實作負責。
    state_update: dict | None = None


class TurnInterceptor(Protocol):
    async def check(self, state: ChatState) -> InterceptResult | None: ...
