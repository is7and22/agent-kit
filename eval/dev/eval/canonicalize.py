"""案例集的 canonical 化。

`pull()` 寫回本地檔前跑一次，讓 `git diff` 只反映真正的內容變更；`check_drift()`
比對 canonical 內容的雜湊。不比對 dataset 的更新時間戳：單獨新增或編輯一筆 item
不一定會更新 dataset 層級的時間戳，最常見的漂移（有人在介面改了一筆）因此偵測
不到。雜湊只依賴「同樣的內容雜湊出同樣的值」。

## 兩條規則

1. dict 鍵一律排序。JSON object 的鍵本來就無序，排序只是選一個決定性的呈現。
2. 只有明確列在 `SORTABLE_ASSERTION_LIST_KEYS` 的 list 才排序。這些是斷言集合，
   comparator 逐條獨立檢查，順序沒有語意。其餘 list 一律保持原順序，尤其是
   `input.turns`（對話輪次）與 `expected_output.per_turn`：順序被打亂時若被排序
   掉，等於把資料損壞藏起來，比沒有 canonicalizer 更糟。

用明確列舉而不是啟發式：啟發式會在新增一種斷言集合時漏判，也可能把真正有序的資料
排掉。代價是新增斷言集合時要手動加一行。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

# 這些 key 底下的 list 是斷言集合，順序無語意，canonicalize 時排序。其餘 list
# （尤其 `turns`、`per_turn`、`items`）一律保持原順序，見模組 docstring。
SORTABLE_ASSERTION_LIST_KEYS = frozenset({
    "final_assert", "never", "assert", "events", "events_absent", "asserts",
})


def canonicalize(value: Any, *, _key: str | None = None) -> Any:
    """遞迴走訪，回傳一份 dict 鍵排序過、`SORTABLE_ASSERTION_LIST_KEYS` 底下
    的 list 也排序過的複本。不改動輸入本身（不是 in-place）。"""
    if isinstance(value, dict):
        return {k: canonicalize(v, _key=k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [canonicalize(v) for v in value]
        if _key in SORTABLE_ASSERTION_LIST_KEYS:
            # 這幾個 key 底下的元素一律是字串（斷言或事件表達式）。不是字串代表資料
            # 形狀不對，讓 TypeError 冒出來，好過排出一個沒意義的順序把問題蓋掉。
            items = sorted(items)
        return items
    return value


def canonical_json(value: Any) -> str:
    """`canonicalize()` 之後序列化成決定性的 JSON 字串。`separators` 去空白，避免
    格式差異影響雜湊。"""
    return json.dumps(canonicalize(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_hash(value: Any) -> str:
    """`canonical_json()` 的 SHA-256。`check_drift()` 拿這個比對，不比對時間戳。"""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
