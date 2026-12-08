"""事件名稱詞彙表：`EvalAdapter` 回報的事件必須是這裡登記過的名字。

事件推導留在項目的 adapter，但名稱不能各叫各的：一邊叫 `field_asked`、另一邊叫
`slot_requested`，跨項目比較與共用的 comparator 就都廢了。這裡不驗推導邏輯對不對
（那是 adapter 自己的單元測試的事），只驗名字有沒有登記過。

新增事件名故意有摩擦：要先加進 `KNOWN_EVENTS`（附一句說明誰在用、什麼時候發生），
才能在 adapter 裡回傳，否則 `validate_event_names()` 直接 raise。不這麼做的話，
事件名漂移是幾個月後才會發現的靜默錯誤。

## 共用表與 `extra_events`

跨項目會拿來比較、或共用 comparator 要認的事件，登記在 `KNOWN_EVENTS`。只有一個項目
用的事件，由該項目在呼叫 `run_all(..., extra_events=...)` 時傳入自己的表，格式同
`KNOWN_EVENTS`（名稱 → 一句說明），不必改共用層。之後第二個項目也要用同語意的事件，
再把它搬進共用表。

`extra_events` 只能新增名稱：與 `KNOWN_EVENTS` 重名會被擋，項目不能改寫共用事件的
說明。合併時產生新的 dict，`KNOWN_EVENTS` 與呼叫端的表都不會被改。
"""
from __future__ import annotations

from collections.abc import Mapping

# 名稱 → 一句話說明（誰會發出這個事件、什麼情況）。登記不代表事件是通用的，只代表
# 名稱空間共用、不會撞名。另一個項目要用同名事件代表相同語意時可以重用；語意不同
# 就取新名字。
KNOWN_EVENTS: dict[str, str] = {
    "field_asked": "表單流程這一輪問了某個欄位（form_slots 記錄的 pending field）",
    "field_advanced": "表單流程的 pending field 從一個欄位換到下一個（上一個已填）",
    "field_reprompted": "某欄位第一次得到「不知道」的回答後，換一種問法再問一次；"
                        "與 field_asked 一起出現，field_asked 標『這輪問了誰』，"
                        "field_reprompted 額外標『這次是重問』",
    "same_field_asked_consecutively": "同一個欄位連續被問超過一次（拒答或卡住的訊號）",
    "flow_completed": "表單所有必填欄位都填完，流程收束",
    "form_slots_cleared": "form_slots 整個被清空（完成、離開表單、或使用者拒絕繼續都可能觸發）",
    "value_overwritten_without_history": "某欄位的值被直接覆寫，沒有保留舊值的更正紀錄（不該發生）",
    "digression": "使用者離題到別的 intent，之後有可能回來",
    "flow_resumed_at_pending_field": "離題或高風險攔截之後，重新回到原本的 pending field",
    "high_risk_intercepted": "高風險攔截器攔下了這一輪（關鍵字或語意層任一命中）",
    "active_flow_preserved": "高風險攔截後 active_flow 沒有被清空",
    "_runner_auto_resumed": "評估裝置自己的簿記事件：遇到非預期的第二個 interrupt 時，"
                            "自動用同一個決定續跑。不是產品事件",
}


def check_extra_events(extra_events: Mapping[str, str] | None) -> None:
    """檢查呼叫端傳入的項目事件表，不合格就 raise `ValueError` 並說怎麼改。

    規矩同 `KNOWN_EVENTS`：名稱是非空字串，說明是一句非空白的話（誰會發出、什麼
    情況）。名稱與 `KNOWN_EVENTS` 重複也擋：共用事件直接用，不重登記，也不讓項目
    改寫共用說明。`None` 或空表直接通過。
    """
    if not extra_events:
        return
    for name, desc in extra_events.items():
        if not isinstance(name, str) or not name:
            raise ValueError(
                f"[dev.eval] extra_events 的事件名稱要是非空字串，收到 {name!r}。"
            )
        if name in KNOWN_EVENTS:
            raise ValueError(
                f"[dev.eval] extra_events 的 {name!r} 已是共用事件（dev.eval.events."
                f"KNOWN_EVENTS），直接用，不要重登記。"
            )
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError(
                f"[dev.eval] extra_events 的 {name!r} 沒有說明。每個名稱要附一句話："
                f"誰會發出這個事件、什麼情況。"
            )


def validate_event_names(
    observations: list[dict], extra_events: Mapping[str, str] | None = None
) -> None:
    """檢查每筆 observation 裡出現的事件名稱都登記過：在 `KNOWN_EVENTS`，或在呼叫端
    傳入的 `extra_events`。

    `observations`：`EvalAdapter.run_case()` 的回傳值，每筆是
    `{"turn_index": int, "state": {...}, "events": [{"event": str, ...}], ...}`。
    `extra_events`：項目自己的事件表，規矩見 `check_extra_events()`。

    不合法就直接 raise，不留到比對階段才發現。未登記的事件名代表 adapter 打錯字
    或詞彙表忘了更新，兩者都該立刻被看到。
    """
    check_extra_events(extra_events)
    known = {**KNOWN_EVENTS, **(extra_events or {})}   # 新的 dict，不動 KNOWN_EVENTS 與呼叫端的表
    unknown: set[str] = set()
    for obs in observations:
        for ev in obs.get("events", []):
            name = ev.get("event") if isinstance(ev, dict) else ev
            if not isinstance(name, str) or name not in known:
                unknown.add(repr(name) if not isinstance(name, str) else name)   # 缺名字的事件也要報出來，不讓 sorted() 撞到 None
    if unknown:
        raise ValueError(
            f"[dev.eval] 未登記的事件名稱：{sorted(unknown)}。跨項目共用的事件加進 "
            f"dev.eval.events.KNOWN_EVENTS；只有這個項目用的，放進呼叫 run_all 時傳的 "
            f"extra_events。兩處都要附一句說明。"
        )
