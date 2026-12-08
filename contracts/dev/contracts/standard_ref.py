"""標準出處：一條護欄或一個檢查點引用了哪個外部標準。

稽核問「這條規則根據什麼」時，答案若只寫在 docstring，改寫時沒有東西擋。寫成
`StandardRef` 掛在宣告上，產生器就能把出處印進文件，漏寫也看得出來。

`LOCAL` 代表「我們自己定的，沒有外部標準可對照」。它與「沒寫」是兩件事：沒寫
分不出是自己定的還是忘了標，所以宣告端要明確寫 `LOCAL`。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StandardRef:
    """一個外部標準的出處。

    `system`：標準的識別碼（例如規範的 URI 或條號）。只是機器可讀的標記，不連網解析。
    `subset`：只取了該標準的一部分。
    `note`：補充說明，例如為什麼只取子集。
    """

    system: str
    subset: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if not self.system.strip():
            raise ValueError("StandardRef.system 不可為空白——空的出處與沒有出處在文件上長得一樣")


class _Local:
    """`LOCAL` 的型別。不直接建立，一律用模組層級的單例 `LOCAL`。"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "LOCAL"


LOCAL = _Local()

#: 宣告出處時可用的值：外部標準，或明確標成自己定的。
Standard = StandardRef | _Local


def describe_standard(ref: Standard) -> str:
    """出處的一行文字，產生器用。"""
    if isinstance(ref, _Local):
        return "自訂（LOCAL）"
    text = ref.system + ("（子集）" if ref.subset else "")
    return f"{text}：{ref.note}" if ref.note else text
