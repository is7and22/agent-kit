"""不變量：人寫「應該成立的事」，機器或人判斷現況。

程式碼推導不出「應該有但沒有的東西」，所以不變量清單由人維護（不變量檔）。每條
不變量二選一：

- `auto`：由登記在 `InvariantRegistry` 的檢查判斷（PASS／VIOLATED）
- `manual`：狀態由人填（`manual_status`），程式碼變了不會有東西提醒，文件照實標明

項目註冊自己的檢查；kit 只帶通用的一條（條件邊命名），在產生器裡。登記表是項目
持有的物件，沒有模組層級的全域登記。

## 回歸規則

VIOLATED 本身不擋 CI（初版必然有已知違反項）。同一條上次 PASS、這次 VIOLATED 才算
回歸，`--check` 會紅。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any


class InvariantStatus(str, Enum):
    PASS = "PASS"
    VIOLATED = "VIOLATED"
    UNKNOWN = "UNKNOWN"
    NOT_APPLICABLE = "N/A"


class CoverageLevel(str, Enum):
    """檢查到的事實與要保證的事實之間的距離。"""

    STATIC_STRUCTURAL = "static-structural"  # 檢查到的就是要保證的
    STATIC_PROXY = "static-proxy"            # 必要但不充分的代理訊號
    MANUAL = "manual"                        # 人工判斷


class CheckKind(str, Enum):
    AUTO = "auto"
    MANUAL = "manual"


@dataclass(frozen=True)
class InvariantResult:
    status: InvariantStatus
    detail: str = ""


@dataclass(frozen=True)
class InvariantCheck:
    """一條自動檢查。`run` 收產生器給的 context，回 `InvariantResult`。

    `verifies`：這條檢查實際驗到什麼、沒驗到什麼，報告照印。PASS 本身不代表完整
    涵蓋，讀者要看得到但書。
    """

    run: Callable[[Any], InvariantResult]
    coverage: CoverageLevel
    verifies: str

    def __post_init__(self) -> None:
        if self.coverage is CoverageLevel.MANUAL:
            raise ValueError("自動檢查的 coverage 不可為 manual")
        if not self.verifies.strip():
            raise ValueError("InvariantCheck.verifies 必填：報告要寫出這條驗到什麼")


class InvariantRegistry:
    """`{不變量 id: InvariantCheck}`。建立後不可變；合併用 `merged`。"""

    def __init__(self, checks: Mapping[str, InvariantCheck] | None = None) -> None:
        self._checks = MappingProxyType(dict(checks or {}))

    def checks(self) -> Mapping[str, InvariantCheck]:
        return self._checks

    def merged(self, other: InvariantRegistry) -> InvariantRegistry:
        dup = sorted(set(self._checks) & set(other.checks()))
        if dup:
            raise ValueError(f"不變量檢查重複登記：{dup}")
        return InvariantRegistry({**self._checks, **other.checks()})


@dataclass(frozen=True)
class InvariantSpec:
    """不變量檔裡的一條。"""

    id: str
    statement: str
    check: CheckKind
    manual_status: InvariantStatus | None = None
    requirements: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.statement.strip():
            raise ValueError(f"不變量的 id 與 statement 必填（id={self.id!r}）")
        if self.check is CheckKind.AUTO and self.manual_status is not None:
            raise ValueError(f"{self.id}：auto 檢查不可填 manual_status，狀態由檢查算出")


_KEYS = frozenset({"id", "statement", "check", "manual_status", "requirements", "note"})


def parse_invariants(data: Mapping[str, object]) -> tuple[InvariantSpec, ...]:
    """不變量檔（解析後的內容）→ `InvariantSpec`。格式錯、id 重複一律 raise。"""
    rows = data.get("invariants")
    if not isinstance(rows, list) or not all(isinstance(r, Mapping) for r in rows):
        raise ValueError("不變量檔必須有 invariants 表格陣列")
    specs: list[InvariantSpec] = []
    for row in rows:
        unknown = sorted(set(row) - _KEYS)
        if unknown:
            raise ValueError(f"不變量 {row.get('id')!r} 有不認得的鍵 {unknown}")
        status = row.get("manual_status")
        reqs = row.get("requirements", [])
        if not isinstance(reqs, list) or not all(isinstance(r, str) for r in reqs):
            raise ValueError(f"不變量 {row.get('id')!r} 的 requirements 必須是字串陣列")
        specs.append(InvariantSpec(
            id=str(row.get("id", "")),
            statement=str(row.get("statement", "")),
            check=CheckKind(row.get("check")),
            manual_status=InvariantStatus(status) if status is not None else None,
            requirements=tuple(reqs),
            note=str(row.get("note", "")),
        ))
    ids = [s.id for s in specs]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"不變量 id 重複：{dup}")
    return tuple(specs)
