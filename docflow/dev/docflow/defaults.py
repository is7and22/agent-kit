"""不呼叫模型的預設實作：分組、選範例、彙總、實驗的逐項判定。

| 部分 | 預設 | 說明 |
|---|---|---|
| 分組 | `DefaultGrouper` | 依欄位分組、依時間切段、小批整批一組 |
| 選範例 | `NoExamples`；`PoolExampleSelector` 從給定的範例池挑 | 評估模式排除本集合由節點負責，實作不必記得 |
| 彙總 | `DefaultAggregator` | 阻擋項不過：還有輪數就改寫，沒有就高風險；產出本身失敗就 fail |
| 實驗 | `FieldMatch` | 欄位逐項比對參考答案 |

載入、遮蔽、規則檢查沒有預設：載入與遮蔽由項目給，規則檢查預設不跑任何一條。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from dev.docflow.model import (
    CheckResult,
    Collection,
    Example,
    Group,
    Item,
    Output,
    Result,
    Verdict,
)

#: 彙總節點替每一輪補上的檢查：產出本身有沒有東西。不過就是 fail，不是改寫
OUTPUT_CHECK = "docflow.output_present"


class DefaultGrouper:
    """分組，三個規則依序：

    1. 項目數低於 `single_group_below`：整批一組
    2. 有 `by_field`：依那個欄位的值分組（沒有那個欄位的放最後一組）
    3. 每組再依時間切段：同一天一段，每段至多 `max_per_segment` 件；相鄰兩段有一段少於
       `merge_below` 件就併起來（併了會超過上限就不併）；沒有時間的項目自成最後一段

    組 id 是 `<集合 id>:g<序號>`，同一份輸入永遠得到同樣的組。
    """

    def __init__(self, *, by_field: str | None = None, max_per_segment: int = 50,
                 merge_below: int = 5, single_group_below: int = 20) -> None:
        if max_per_segment < 1:
            raise ValueError("max_per_segment 至少 1")
        self.by_field = by_field
        self.max_per_segment = max_per_segment
        self.merge_below = merge_below
        self.single_group_below = single_group_below

    def settings(self) -> dict[str, Any]:
        return {"by_field": self.by_field, "max_per_segment": self.max_per_segment,
                "merge_below": self.merge_below, "single_group_below": self.single_group_below}

    def group(self, items: Sequence[Item]) -> list[Group]:
        if not items:
            return []
        cid = items[0].collection_id
        ordered = sorted(items, key=lambda i: (i.seq, i.id))
        if len(ordered) < self.single_group_below:
            return [Group(id=f"{cid}:g0", item_ids=tuple(i.id for i in ordered), label="全部")]
        buckets: dict[str, list[Item]] = {}
        unkeyed: list[Item] = []
        for item in ordered:
            if self.by_field is None:
                buckets.setdefault("", []).append(item)
            elif self.by_field in item.fields:
                buckets.setdefault(str(item.fields[self.by_field]), []).append(item)
            else:
                unkeyed.append(item)
        parts: list[tuple[str, list[Item]]] = list(buckets.items())
        if unkeyed:
            parts.append((f"（沒有 {self.by_field}）", unkeyed))
        groups: list[Group] = []
        for key, members in parts:
            for segment in self._segments(members):
                label = " ".join(x for x in (key, _span(segment)) if x)
                groups.append(Group(id=f"{cid}:g{len(groups)}", item_ids=tuple(i.id for i in segment),
                                    label=label))
        return groups

    def _segments(self, items: list[Item]) -> list[list[Item]]:
        timed = sorted((i for i in items if i.time is not None),
                       key=lambda i: (i.time or datetime.min, i.seq, i.id))
        untimed = [i for i in items if i.time is None]
        by_day: dict[object, list[Item]] = {}
        for item in timed:
            by_day.setdefault(item.time.date() if item.time else None, []).append(item)
        cut = [day[n:n + self.max_per_segment]
               for day in by_day.values() for n in range(0, len(day), self.max_per_segment)]
        merged: list[list[Item]] = []
        for seg in cut:
            prev = merged[-1] if merged else None
            small = len(seg) < self.merge_below or (prev is not None and len(prev) < self.merge_below)
            if prev is not None and small and len(prev) + len(seg) <= self.max_per_segment:
                prev.extend(seg)
            else:
                merged.append(list(seg))
        untimed_cut = [untimed[n:n + self.max_per_segment] for n in range(0, len(untimed), self.max_per_segment)]
        return merged + untimed_cut


def _span(items: Sequence[Item]) -> str:
    times = [i.time for i in items if i.time is not None]
    if not times:
        return "（沒有時間）"
    first, last = min(times), max(times)
    return first.date().isoformat() if first.date() == last.date() else \
        f"{first.date().isoformat()}～{last.date().isoformat()}"


class NoExamples:
    """不給範例。"""

    def select(self, collection: Collection, k: int, exclude: frozenset[str]) -> list[Example]:
        return []


class PoolExampleSelector:
    """從範例池依序挑前 `k` 個不在 `exclude` 的範例。"""

    def __init__(self, pool: Sequence[Example]) -> None:
        self.pool = tuple(pool)

    def select(self, collection: Collection, k: int, exclude: frozenset[str]) -> list[Example]:
        return [e for e in self.pool if e.collection_id not in exclude][:k]


class DefaultAggregator:
    """`max_revisions` 是改寫輪數上限（0 到 2）。

    - `OUTPUT_CHECK` 不過：FAIL
    - 阻擋項全過（只警告的不算）：PASS
    - 有阻擋項不過：`round < max_revisions` 回 REVISE，否則 HIGH_RISK
    """

    def __init__(self, max_revisions: int = 1) -> None:
        self.max_revisions = max_revisions

    def decide(self, results: Sequence[CheckResult], round: int) -> Verdict:
        if any(r.check_id == OUTPUT_CHECK and not r.passed for r in results):
            return Verdict.FAIL
        if all(r.passed or not r.blocking for r in results):
            return Verdict.PASS
        return Verdict.REVISE if round < self.max_revisions else Verdict.HIGH_RISK


def review_score(results: Sequence[CheckResult]) -> float:
    """一輪的分數：有分數的項目取分數，沒有的過算 1、不過算 0，取平均。沒有任何項目算 1。"""
    values = [r.score if r.score is not None else (1.0 if r.passed else 0.0)
              for r in results if r.check_id != OUTPUT_CHECK]
    return sum(values) / len(values) if values else 1.0


def _norm(value: Any) -> str:
    return " ".join(str(value).split()) if value is not None else ""


class FieldMatch:
    """參考答案的形狀：`{"fields": {欄位: 值}, "verdict": "pass"}`，兩個鍵都可省。

    欄位比對前把空白正規化；參考答案寫 null 的欄位，產出也要是空。
    """

    def compare(self, result: Result, output: Output | None,
                expected: Mapping[str, Any]) -> list[CheckResult]:
        checks: list[CheckResult] = []
        if "verdict" in expected:
            checks.append(CheckResult(
                check_id="verdict", passed=result.verdict.value == expected["verdict"],
                reason=f"預期 {expected['verdict']}，實際 {result.verdict.value}"))
        actual = dict(output.fields) if output is not None else {}
        for name, want in dict(expected.get("fields") or {}).items():
            got = actual.get(name)
            checks.append(CheckResult(
                check_id=f"field.{name}", passed=_norm(got) == _norm(want),
                reason=f"預期 {want!r}，實際 {got!r}"))
        return checks
