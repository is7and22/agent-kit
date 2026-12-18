"""最底層：各層共用的字詞、表格與序列化。不 import 本套件的任何模組。

`fingerprint` 從 `dev.prompts` 轉出，舊的 import 路徑照用。

## 「未宣告」與「無法判定」是兩件事

| 狀態 | 意思 | `--require-declared` |
|---|---|---|
| 未宣告 | 程式碼上沒寫宣告 | 擋 |
| 無法判定 | 宣告了，但靜態看不出有沒有兌現（例：護欄在執行期才生效） | 不擋 |

兩者混成一種的話，`--require-declared` 會擋到不該擋的，而且沒有訊息指出是哪一種。
所以兩個字串只定義在這裡，其他模組引用常數，不各自手打。
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Sequence

# 指紋只有一份定義，在 dev.prompts：提示詞檔、鎖檔、trace 與本文件同一個值
from dev.prompts import fingerprint as fingerprint

UNDECLARED = "未宣告"
UNDECIDABLE = "無法判定"
NONE = "—"

#: 節點 × 檢查點矩陣的格子狀態（另有 `UNDECIDABLE` 帶原因）
DECLARED = "宣告"
DECLARED_WIRED = "宣告，接線一致"
WIRED_UNDECLARED = "做了沒宣告"


def dump_json(data: object) -> str:
    """facts JSON 的唯一序列化：鍵排序、固定縮排、結尾換行。"""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def cell(value: object) -> str:
    """表格格子：空值印 `—`，`|` 與換行跳脫。"""
    text = NONE if value in (None, "", (), []) else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def code_list(items: Iterable[str]) -> str:
    joined = "、".join(f"`{i}`" for i in items)
    return joined or NONE


def table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return lines


_ESCAPES = (("#", "#35;"), ("&", "#amp;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"),
            ("|", "#124;"), ("`", "#96;"))


def mermaid_text(value: str) -> str:
    """放進 Mermaid 雙引號裡的文字。`#` 最先換：後面換出來的實體碼都以 `#` 開頭。"""
    for raw, code in _ESCAPES:
        value = value.replace(raw, code)
    return "<br/>".join(value.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
