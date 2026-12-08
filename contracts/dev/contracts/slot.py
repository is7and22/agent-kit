"""多輪收集的欄位宣告（`SlotSpec`）。

多輪表單要收哪些欄位、哪些必填、怎麼解析，若只寫在 flow 的程式碼裡，文件只能從
程式碼猜。寫成一組 `SlotSpec`，flow 與文件產生器讀同一份。

`resolution` 是自由字串，由項目決定詞彙（例如 `free_text`、`lookup`）：kit 不知道
項目有哪些解析方式。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SlotSpec:
    """一個要收集的欄位。"""

    name: str
    required: bool
    resolution: str
    description: str

    def __post_init__(self) -> None:
        for field_name in ("name", "resolution", "description"):
            if not str(getattr(self, field_name)).strip():  # 動態取值：逐欄檢查自己的欄位
                raise ValueError(f"SlotSpec.{field_name} 不可為空白（slot={self.name!r}）")


def validate_slots(slots: object, where: str) -> tuple[SlotSpec, ...]:
    """確認一組 slot 宣告的形狀：非空 tuple、元素都是 `SlotSpec`、名稱不重複。"""
    if not isinstance(slots, (tuple, list)) or not slots:
        raise TypeError(f"{where} 必須是非空的 SlotSpec tuple，收到 {type(slots).__name__}")
    bad = [s for s in slots if not isinstance(s, SlotSpec)]
    if bad:
        raise TypeError(f"{where} 含非 SlotSpec 的元素：{bad!r}")
    names = [s.name for s in slots]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"{where} 的 slot 名稱重複：{dup}")
    return tuple(slots)
