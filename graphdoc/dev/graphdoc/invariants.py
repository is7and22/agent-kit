"""不變量評估、kit 內建的那一條檢查、需求覆蓋率、回歸判定。

## 回歸怎麼判

讀上一次版控裡的 facts JSON 的 `invariants[].status`，不解析 markdown 表格：表格的欄位
順序一改，解析就會取錯欄，取錯欄的結果是永遠不紅。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dev.contracts.invariant import (
    CheckKind,
    CoverageLevel,
    InvariantCheck,
    InvariantRegistry,
    InvariantResult,
    InvariantSpec,
    InvariantStatus,
)
from dev.graphdoc.graphread import GraphEdge, GraphNode

CONDITIONAL_EDGE_NAMING = "conditional-edge-naming"


@dataclass(frozen=True)
class InvariantContext:
    """檢查收到的東西。項目的檢查也收這一份。"""

    agent: Any
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    tools: tuple[dict[str, Any], ...]


def _conditional_edge_naming(ctx: InvariantContext) -> InvariantResult:
    project_nodes = {n.id for n in ctx.nodes if not n.is_kit}
    bad = sorted(
        f"{e.source} → {e.target}" for e in ctx.edges
        if e.conditional and e.label is None and e.source in project_nodes
    )
    if bad:
        return InvariantResult(InvariantStatus.VIOLATED, "沒有條件標籤的條件邊：" + "、".join(bad))
    return InvariantResult(InvariantStatus.PASS)


def builtin_checks() -> InvariantRegistry:
    """kit 內建的不變量檢查。每次呼叫回新的登記表，不放模組層級的全域。"""
    return InvariantRegistry({
        CONDITIONAL_EDGE_NAMING: InvariantCheck(
            run=_conditional_edge_naming,
            coverage=CoverageLevel.STATIC_STRUCTURAL,
            verifies=(
                "讀編譯後的圖（xray=1）：項目自有節點出發的條件邊，path_map 的鍵等於目標節點名"
                "（LangGraph 因此不留標籤）就算違反。kit 的框架節點（IntentRouter 依 intent 名"
                "路由、ReAct 子圖）不在範圍內。"
            ),
        ),
    })


def evaluate(specs: tuple[InvariantSpec, ...], registry: InvariantRegistry,
             ctx: InvariantContext) -> list[dict[str, Any]]:
    checks = registry.checks()
    missing = sorted(s.id for s in specs if s.check is CheckKind.AUTO and s.id not in checks)
    if missing:
        raise LookupError(f"不變量檔標 auto 的 {missing} 沒有登記檢查；登記在 GraphDocProject.invariant_checks")
    rows: list[dict[str, Any]] = []
    for spec in sorted(specs, key=lambda s: s.id):
        if spec.check is CheckKind.AUTO:
            check = checks[spec.id]
            result = check.run(ctx)
            status, detail = result.status, result.detail
            coverage, verifies = check.coverage.value, check.verifies
        else:
            status = spec.manual_status or InvariantStatus.UNKNOWN
            detail, coverage = "", CoverageLevel.MANUAL.value
            verifies = "人工複核，非機器檢查。程式碼變了不會有東西提醒回來改這個狀態"
        rows.append({
            "id": spec.id, "statement": spec.statement, "check": spec.check.value,
            "status": status.value, "detail": detail, "coverage": coverage,
            "verifies": verifies, "requirements": list(spec.requirements), "note": spec.note,
        })
    return rows


def requirement_coverage(doc: str | None, pattern: str, base_dir: Path,
                         specs: tuple[InvariantSpec, ...]) -> dict[str, Any]:
    """需求文件裡的規則編號，有幾條被不變量引用。沒宣告需求文件就不算數字。"""
    if doc is None:
        return {"declared": False}
    path = base_dir / doc
    if not path.is_file():
        raise FileNotFoundError(f"設定的 requirement_doc 找不到：{doc}")
    rules = sorted(set(re.findall(pattern, path.read_text(encoding="utf-8"))))
    cited = {r for s in specs for r in s.requirements}
    return {
        "declared": True,
        "doc": doc,
        "rules": rules,
        "covered": [r for r in rules if r in cited],
        "uncovered": [r for r in rules if r not in cited],
        "unknown": sorted(cited - set(rules)),
    }


def regressions(previous: list[dict[str, Any]], current: list[dict[str, Any]]) -> list[str]:
    """上次 PASS、這次 VIOLATED 的不變量 id。"""
    before = {row["id"]: row["status"] for row in previous}
    return sorted(
        row["id"] for row in current
        if row["status"] == InvariantStatus.VIOLATED.value
        and before.get(row["id"]) == InvariantStatus.PASS.value
    )
