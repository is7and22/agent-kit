"""評估案例的載入與版本解析。

版本的單一來源是目錄本身，不是任何程式裡的字面路徑。若同步工具與評估入口各記一份
`cases.v5.json`，升版時漏改一處：同步會對著已刪除的檔案報錯（吵，會被發現）；
評估則會安靜地拿舊版案例跑出好看的分數（靜默漂移，難抓）。

`resolve_latest_cases_path()` 掃 `cases.v{n}.json`，回傳版本號最大的那個，就算
舊檔忘了刪也不會選錯。呼叫端仍可明確指定路徑，這裡只決定沒指定時的預設。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_VERSION_RE = re.compile(r"^cases\.v(\d+)\.json$")


def resolve_latest_cases_path(directory: Path) -> Path:
    """掃 `directory` 底下的 `cases.v{n}.json`，回傳版本號最大的那個。

    找不到任何符合的檔案就 raise——沒有案例集可跑，讓呼叫端立刻知道，不是回傳
    `None` 讓後面某處用 `.json()` 炸出一個不相干的錯誤。
    """
    candidates = [
        (int(m.group(1)), p)
        for p in directory.glob("cases.v*.json")
        if (m := _VERSION_RE.match(p.name))
    ]
    if not candidates:
        raise FileNotFoundError(
            f"[dev.eval] {directory} 底下找不到任何 cases.v{{n}}.json"
        )
    _, path = max(candidates, key=lambda t: t[0])
    return path


def load_cases(cases_path: Path) -> dict:
    """讀案例集 JSON。

    TODO：案例不得斷言其輸入無法觸發的東西。斷言裡出現收束事件（例如
    `flow_completed`）的案例，`turns` 必須湊齊全部必填欄位，否則是壞案例，不是
    agent 失敗。這條 lint 尚未實作。判準直接看斷言本身（`assert`、`final_assert`、
    `never`），不另設一個要人重複宣告的欄位。
    """
    return json.loads(cases_path.read_text(encoding="utf-8"))
