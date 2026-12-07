"""節點的 I/O 宣告：讀哪些 state key、寫哪些。

宣告式工作流的節點是資料，讀寫什麼推導得出來；對話引擎的節點是 Python 函式，推導
不出來。沒有宣告的話，稽核產物、上下游相容檢查、資料流追蹤都只能做半套。

## 為什麼是獨立的裝飾器，不擴充 `@implements`

「這個節點讀寫什麼」與「這個節點扮演哪個檢查點面向」是正交的兩件事。樣板回覆
這類節點不對應任何檢查點，一樣讀寫 state；掛在 `@implements` 上會讓它們無處宣告，
或被迫掛一個假的檢查點。`@implements(extracts=...)` 保留：它宣告的是實體抽取產出
哪些資料欄位，語意比 `writes` 窄（`writes` 也含控制流欄位）。

## 建構期驗證

與 `extracts` 同一套：宣告的每個名字都必須是節點 `state` 參數型別的欄位，否則在
模組載入當下 `ValueError`。打錯 state key 不會有執行期錯誤（`state.get("typo")`
只回 None），這層驗證是唯一會說話的地方。
"""
from __future__ import annotations

import typing


def node_io(*, summary: str, label: str, reads: tuple[str, ...] = (), writes: dict[str, str] | None = None,
            personal_data: str | None = None, phase: str | None = None):
    """宣告這個節點讀寫哪些 state key。

    `summary`：必填，一句話說明這個節點在流程裡做什麼。可選的話，沒人填時產物印
    一個空欄位，而空欄位與「這個節點真的沒事做」長得一樣。必填讓忘了寫說明在模組
    載入當下就壞。不用 docstring 第一行：那一行常是實作註記，不是這件事。

    `label`：必填，流程圖上的短標籤（例：「確認閘門」）。沒有標籤的節點在圖上只能
    印函式名。

    `personal_data`：選填。節點碰到個資、而產生器推導不出來時才宣告，一句話說明碰到
    什麼。推導得出的（把對話送給外部 LLM、呼叫寫入型 tool）不必宣告。

    `phase`：選填，節點屬於流程的哪個階段（例：「確認」「填表」），流程圖依它分組。
    一個 agent 的節點應該全部宣告或都不宣告。

    `reads`：讀取的 state key。
    `writes`：`{state key: 型別}`。型別可留空字串；帶型別才驗得了型別相容，不帶就只
    驗 key 存在。

    `reads`、`writes` 的名字都會在裝飾當下核對是否為節點 `state` 參數型別的欄位。
    """
    writes = dict(writes or {})
    if not (summary or "").strip():
        raise ValueError(
            "node_io(summary=…) 必填且不可為空白——產物的節點說明欄直接用它。"
            "空的說明與「這個節點沒事做」在產物上長得一樣。"
        )

    if not (label or "").strip():
        raise ValueError("node_io(label=…) 必填且不可為空白——流程圖的節點標籤直接用它。")

    def decorator(fn):
        declared = set(reads) | set(writes)
        if declared:
            hints = typing.get_type_hints(fn)
            state_cls = hints.get("state")
            if state_cls is None:
                raise ValueError(
                    f"{getattr(fn, '__qualname__', fn)}：帶 node_io 的節點函式必須有"  # 動態取值：任意可呼叫物件不一定有這個 dunder，只用於訊息與識別
                    "型別標注的 `state` 參數，才能核對 state key 是否存在"
                )
            known = set(typing.get_type_hints(state_cls).keys())
            unknown = sorted(declared - known)
            if unknown:
                raise ValueError(
                    f"{fn.__qualname__}：node_io 宣告的 {unknown} 不是 "
                    f"{state_cls.__name__} 的欄位。打錯 state key 不會有執行期錯誤"
                    "（`state.get(...)` 只是回 None），這裡是唯一會說話的地方。"
                )
        fn.__node_reads__ = tuple(reads)
        fn.__node_writes__ = writes
        fn.__node_summary__ = summary.strip()
        fn.__node_label__ = label.strip()
        if personal_data:
            fn.__node_personal_data__ = personal_data.strip()
        if phase:
            fn.__node_phase__ = phase.strip()
        return fn

    return decorator


def mark_node(fn, *, label: str, phase: str = "", personal_data: str = ""):
    """替沒有 `@node_io` 的框架節點掛上流程圖要讀的屬性（與 `node_io` 同一組屬性名）。

    框架節點（攔截、意圖判斷、樣板回覆）沒有 state 讀寫可宣告，套不上 `node_io`。
    集中到這裡設定，屬性名只在本模組出現，型別檢查器也不必對每個呼叫點逐一放行。
    """
    if not label.strip():
        raise ValueError("mark_node(label=…) 不可為空白——流程圖的節點標籤直接用它。")
    fn.__node_label__ = label.strip()
    if phase.strip():
        fn.__node_phase__ = phase.strip()
    if personal_data.strip():
        fn.__node_personal_data__ = personal_data.strip()
    return fn


def route_labels(labels: dict[str, str]):
    """宣告路由函式每個回傳值的說明（狀態轉移表用）。

    路由函式回傳的是給程式看的鍵（`field_missing`），讀文件的人要的是「什麼情況」。
    說明寫在路由函式旁邊，改了回傳值就看得到要一起改。空白說明直接報錯。
    """
    empty = [k for k, v in labels.items() if not (v or "").strip()]
    if empty:
        raise ValueError(f"route_labels 的 {empty} 說明是空的")

    def decorator(fn):
        fn.__route_labels__ = dict(labels)
        return fn

    return decorator
