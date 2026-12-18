"""資料模型：集合、項目、附件、分組、產出、檢查結果、審稿紀錄。

全部是不可變的 dataclass。state 只放 id 與 hash，本身不進 state；全文放 `DocStore`。

## hash 怎麼算

- `Item.hash`：由項目自己的內容算（父項目、序號、時間、文字、欄位），id 不算在內：同一份
  內容換了 id 還是同一個 hash
- `collection_hash(collection, items)`：業務類型、meta 與每個項目的 hash（依 seq、id 排序）

冪等鍵是 `(collection hash, step, step_version)`，見 `dev.docflow.store`。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class Level(StrEnum):
    """產出的層級。"""

    GROUP = "group"      # 一組的摘要
    COMBINE = "combine"  # 合併後的摘要
    FINAL = "final"      # 加上欄位的最終產出（含每一輪改寫版）


class Verdict(StrEnum):
    """彙總的判定。"""

    PASS = "pass"
    REVISE = "revise"
    HIGH_RISK = "high_risk"
    FAIL = "fail"


@dataclass(frozen=True)
class Item:
    """集合裡的一件。`hash` 由內容算出，不收參數。"""

    id: str
    collection_id: str
    seq: int
    text: str
    parent_id: str | None = None
    time: datetime | None = None
    fields: Mapping[str, Any] = field(default_factory=dict)
    hash: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "hash", _digest({
            "parent_id": self.parent_id, "seq": self.seq,
            "time": self.time.isoformat() if self.time else None,
            "text": self.text, "fields": dict(self.fields),
        }))


@dataclass(frozen=True)
class Attachment:
    """項目的附件。`elements` 是附件拆出的結構（表格列、段落），形狀由 Loader 決定。

    預設實作不把附件送進模型：要送就由 Loader 併進項目文字，那樣才會經過遮蔽。
    """

    id: str
    item_id: str
    kind: str
    text: str = ""
    elements: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class Collection:
    """一批文件。`kind` 是業務類型字串，kit 不解讀。

    `items`、`attachments` 只在 Loader 交出時帶著，載入節點存進 `DocStore` 後 state 只留 id
    與 hash。`missing` 是 Loader 回報缺了的來源，會原樣寫進產出。
    """

    id: str
    kind: str
    meta: Mapping[str, Any] = field(default_factory=dict)
    items: tuple[Item, ...] = ()
    attachments: tuple[Attachment, ...] = ()
    missing: tuple[str, ...] = ()


def collection_hash(collection: Collection, items: Sequence[Item]) -> str:
    ordered = sorted(items, key=lambda i: (i.seq, i.id))
    return _digest({"kind": collection.kind, "meta": dict(collection.meta),
                    "items": [i.hash for i in ordered]})


def settings_hash(value: Any) -> str:
    """設定值的指紋，給 step_version 用。"""
    return _digest(value)


@dataclass(frozen=True)
class Group:
    id: str
    item_ids: tuple[str, ...]
    label: str = ""
    parent_id: str | None = None


@dataclass(frozen=True)
class Evidence:
    """一個值的出處：哪一件、引了哪段原文。"""

    item_id: str
    quote: str


@dataclass(frozen=True)
class Output:
    """一份產出。`evidence` 是 `{欄位名: (出處, ...)}`；引文對不回原文的值已在抽取時清空。"""

    id: str
    collection_id: str
    level: Level
    text: str
    fields: Mapping[str, Any] = field(default_factory=dict)
    evidence: Mapping[str, tuple[Evidence, ...]] = field(default_factory=dict)
    group_id: str | None = None
    round: int = 0


@dataclass(frozen=True)
class CheckResult:
    """一項檢查的結果。`blocking=False` 只警告，不會讓判定變成改寫或高風險。"""

    check_id: str
    passed: bool
    blocking: bool = True
    reason: str = ""
    evidence: tuple[Evidence, ...] = ()
    score: float | None = None


@dataclass(frozen=True)
class Review:
    """一輪審稿：這一輪審的是哪一版、各項結果、判定與分數。"""

    round: int
    output_id: str
    results: tuple[CheckResult, ...]
    verdict: Verdict
    score: float


@dataclass(frozen=True)
class Example:
    """給摘要參考的範例。`collection_id` 是範例出自哪個集合：評估模式靠它排除本集合。"""

    id: str
    collection_id: str
    source: str
    summary: str


@dataclass(frozen=True)
class Skipped:
    """遮蔽時被略過的一件：只記 id 與原因，不含原文。"""

    item_id: str
    reason: str


@dataclass(frozen=True)
class Result:
    """一個集合跑完的結果：最後選用的版本、判定、每輪審稿、缺的來源。失敗時 `error` 有值。

    `skipped` 是遮蔽時被略過的項目（`DocflowConfig.on_empty_item="skip"` 才會有）。
    """

    collection_id: str
    verdict: Verdict
    output_id: str | None
    reviews: tuple[Review, ...] = ()
    missing: tuple[str, ...] = ()
    error: str = ""
    skipped: tuple[Skipped, ...] = ()
