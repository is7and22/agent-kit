"""`EvalAdapter`：項目要實作的介面。

`dev.eval` 只認識 `case`（純 dict）與 `observations`（純 dict list）。怎麼把一句
文字變成 observations（建圖、跑對話、推導事件）是項目的事，由這個 Protocol 定義
形狀。

接縫落在純資料邊界，不落在「通用表單事件」與「項目事件」之間：推導
`field_asked`、`form_slots_cleared` 這類事件要知道 pending field 怎麼算、
form_slots 長什麼樣，那已經是項目的資料形狀。硬切會讓 `dev.eval` 也得認得它。

用 `typing.Protocol` 而不是抽象基底類別：實作不必繼承任何東西，形狀對得上就能傳進來。
"""
from __future__ import annotations

from typing import Protocol


class EvalAdapter(Protocol):
    async def run_case(self, case: dict, *, verbose: bool = False) -> list[dict]:
        """把 `case["input"]["turns"]` 逐輪餵進 agent，回傳全深度記錄。

        回傳值是 observations：`list[dict]`，每筆形狀
        `{"turn_index": int, "state": dict, "events": list[dict], ...}`——
        `state` 的欄位值形狀由項目決定，`comparator.compare_case()` 只做子集比對，
        不假設內部結構；`events` 裡每個 `event` 名稱必須登記在
        `dev.eval.events.KNOWN_EVENTS`。

        觀察值可以帶額外欄位（例如原始 `form_slots`、`active_flow`、`reply`）供除錯，
        比對只讀 `turn_index`、`state`、`events`。

        `depth_reached`（選填）：最後一輪觀察值可以附加這個字串，由 adapter 判斷
        案例跑到哪個深度（例如「只做了抽取」「流程收束完成」）。哪些事件代表什麼
        深度是項目知識，`run_all()` 原樣放進報告，不解讀；沒附加就是 `None`。
        """
        ...
