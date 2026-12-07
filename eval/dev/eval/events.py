"""事件名稱詞彙表：`EvalAdapter` 回報的事件必須是這裡登記過的名字。

事件推導留在項目的 adapter，但名稱不能各叫各的：一邊叫 `field_asked`、另一邊叫
`slot_requested`，跨項目比較與共用的 comparator 就都廢了。這裡不驗推導邏輯對不對
（那是 adapter 自己的單元測試的事），只驗名字有沒有登記過。

新增事件名故意有摩擦：要先加進 `KNOWN_EVENTS`（附一句說明誰在用、什麼時候發生），
才能在 adapter 裡回傳，否則 `validate_event_names()` 直接 raise。不這麼做的話，
事件名漂移是幾個月後才會發現的靜默錯誤。
"""
from __future__ import annotations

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


def validate_event_names(observations: list[dict]) -> None:
    """檢查每筆 observation 裡出現的事件名稱都在 `KNOWN_EVENTS` 裡登記過。

    `observations`：`EvalAdapter.run_case()` 的回傳值，每筆是
    `{"turn_index": int, "state": {...}, "events": [{"event": str, ...}], ...}`。

    不合法就直接 raise，不留到比對階段才發現。未登記的事件名代表 adapter 打錯字
    或詞彙表忘了更新，兩者都該立刻被看到。
    """
    unknown: set[str] = set()
    for obs in observations:
        for ev in obs.get("events", []):
            name = ev.get("event") if isinstance(ev, dict) else ev
            if not isinstance(name, str) or name not in KNOWN_EVENTS:
                unknown.add(repr(name) if not isinstance(name, str) else name)   # 缺名字的事件也要報出來，不讓 sorted() 撞到 None
    if unknown:
        raise ValueError(
            f"[dev.eval] 未登記的事件名稱：{sorted(unknown)}。先加進 "
            f"dev.eval.events.KNOWN_EVENTS（附一句說明）才能在 adapter 裡使用。"
        )
