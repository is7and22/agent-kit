"""FormEscapeDetector：表單進行中「這句話是要離開表單嗎」的可注入策略。

`IntentRouter` 預設的表單內離開判斷靠主分類器的信心與 margin
（`escape_confidence_threshold`／`escape_margin_threshold`），前提是分類器給得出
校準過的分數。embedding 分類器給得出，LLM 自報的信心給不出。改用 LLM 分類的 agent
注入這個策略取代那段判斷；沒注入時 `IntentRouter` 行為完全不變。

## 介面照引擎需要定義，不照任何實作

引擎在表單內只需要知道：「這句話與目前表單的狀態，要不要離開」。`last_prompt`
是上一則助理訊息（通常就是正在問的那一題），引擎本來就拿得到，不需要認識任何
flow 的 `form_slots` 結構。

## 分工

偵測器只回答「離不離開、離開去哪（知道的話）」。清不清 `active_flow`、離開後
去處不明時怎麼決定，是 `IntentRouter` 的事。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EscapeDecision:
    leave: bool
    # 做出這個決定的層，只供 log 與評估記錄決策路徑用，引擎不依它分岔。
    source: str
    # 離開後要去的 intent；None 代表偵測器不知道，由 `IntentRouter` 再分類決定。
    target_intent: str | None = None


class FormEscapeDetector(Protocol):
    async def detect(
        self, text: str, *, active_flow: str, last_prompt: str | None,
    ) -> EscapeDecision: ...
