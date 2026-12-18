"""節點事實與節點 × 檢查點矩陣。資料只從宣告與圖來。

## 格子怎麼判

每個檢查點對一個節點有兩個來源：宣告（`@implements`）與接線（能讀到的話）。

| 檢查點 | 接線讀什麼 |
|---|---|
| 工具呼叫 | `grant_tools` 戳的 `__granted_tools__`、節點本身是 `ToolNode` |
| 長期記憶 | `@requires_capability(LONG_TERM_MEMORY)` |
| 護欄 | `enforces` 指到的政策（`enforces` 不收 `RULE` 指法，所以載體上只有 `SITE` 政策） |
| 人機協作 | 沒有：`interrupt()` 是執行期呼叫，圖上看不出 |
| 其他 | 沒有第二個來源 |

宣告且接線有 → 宣告，接線一致；接線有而沒宣告 → 做了沒宣告；宣告了而這一維靜態
讀不到 → 無法判定（附原因）。「無法判定」不擋 `--require-declared`。
"""
from __future__ import annotations

from typing import Any

from dev.contracts.capability import Capability, required_capabilities
from dev.contracts.checkpoint import CHECKPOINT_IDS, Checkpoint
from dev.contracts.guardrail import GuardrailPolicies, enforced_guardrails
from dev.contracts.tool_access import granted_tools
from dev.graphdoc.graphread import GraphNode
from dev.graphdoc.text import (
    DECLARED,
    DECLARED_WIRED,
    NONE,
    UNDECIDABLE,
    WIRED_UNDECLARED,
)

_HITL_REASON = "interrupt() 是執行期呼叫，圖上看不出"
_GUARD_NO_SITE = "宣告了護欄，但沒有 enforces 指到任何政策"
_WIRE_MISSING = "宣告了，但沒有讀到接線（不是經 grant_tools、ToolNode 或能力宣告給的）"


def _attr(fn: Any, name: str, default: Any) -> Any:
    return getattr(fn, name, default) if fn is not None else default  # 動態取值：自家標記屬性，沒標的節點沒有


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _wired_cell(declared: bool, wired: bool) -> dict[str, str]:
    if declared and wired:
        return {"state": DECLARED_WIRED, "reason": ""}
    if wired:
        return {"state": WIRED_UNDECLARED, "reason": ""}
    if declared:
        return {"state": UNDECIDABLE, "reason": _WIRE_MISSING}
    return {"state": NONE, "reason": ""}


def _guard_cell(node_id: str, declared: bool, policies: GuardrailPolicies | None,
                fn: Any) -> dict[str, str]:
    enforced = enforced_guardrails(fn) if fn is not None else ()
    if policies is not None:
        unknown = sorted(g.value for g in enforced if g not in policies.policies())
        if unknown:
            raise LookupError(f"節點 {node_id} enforces 的護欄 {unknown} 沒有登記在項目的 guardrail_policies")
    if not declared and not enforced:
        return {"state": NONE, "reason": ""}
    if not enforced:
        return {"state": UNDECIDABLE, "reason": _GUARD_NO_SITE}
    return _wired_cell(declared, True)


def node_facts(node: GraphNode, policies: GuardrailPolicies | None) -> dict[str, Any]:
    fn = node.fn
    checkpoints = _unique([c.value for c in _attr(fn, "__checkpoints__", []) if isinstance(c, Checkpoint)])
    granted = [k.value for k in granted_tools(fn)] if fn is not None else []
    capabilities = [c.value for c in required_capabilities(fn)] if fn is not None else []
    guardrails = [g.value for g in enforced_guardrails(fn)] if fn is not None else []
    has_decl = node.is_tool_node or _attr(fn, "__node_label__", None) is not None
    cells: dict[str, dict[str, str]] = {}
    for cp in CHECKPOINT_IDS:
        declared = cp in checkpoints
        if node.is_tool_node and cp == Checkpoint.TOOL_CALLING.value:
            cells[cp] = {"state": DECLARED_WIRED, "reason": "ToolNode 的 tools_by_name 本身就是宣告"}
        elif cp == Checkpoint.TOOL_CALLING.value:
            cells[cp] = _wired_cell(declared, bool(granted))
        elif cp == Checkpoint.LONG_TERM_MEMORY.value:
            cells[cp] = _wired_cell(declared, Capability.LONG_TERM_MEMORY.value in capabilities)
        elif cp == Checkpoint.GUARDRAILS.value:
            cells[cp] = _guard_cell(node.id, declared, policies, fn)
        elif cp == Checkpoint.HUMAN_IN_THE_LOOP.value and declared:
            cells[cp] = {"state": UNDECIDABLE, "reason": _HITL_REASON}
        else:
            cells[cp] = {"state": DECLARED if declared else NONE, "reason": ""}
    return {
        "id": node.id,
        "flow": node.flow,
        "owner": "kit" if node.is_kit else "項目",
        "declared": has_decl,
        "label": _attr(fn, "__node_label__", None),
        "summary": _attr(fn, "__node_summary__", None),
        "phase": _attr(fn, "__node_phase__", None),
        "reads": list(_attr(fn, "__node_reads__", ())),
        "writes": dict(sorted(dict(_attr(fn, "__node_writes__", {})).items())),
        "checkpoints": checkpoints,
        "tools": _unique([*granted, *node.bound_tools]),
        "capabilities": capabilities,
        "guardrails": guardrails,
        "retry_attempts": node.retry_attempts,
        "cells": cells,
    }


def reply_markers(nodes: list[GraphNode]) -> dict[str, tuple[bool, bool]]:
    """`{節點 id: (有 @llm_reply_node, 有 @text_reply_node)}`：前者宣告呼叫模型，後者宣告不呼叫。"""
    return {n.id: (bool(_attr(n.fn, "__llm_reply_node__", False)), bool(_attr(n.fn, "__text_reply_node__", False)))
            for n in nodes}


def matrix_columns(nodes: list[dict[str, Any]]) -> list[str]:
    """有任何節點不是 `—` 的檢查點，依 `CHECKPOINT_IDS` 順序。"""
    return [cp for cp in CHECKPOINT_IDS if any(n["cells"][cp]["state"] != NONE for n in nodes)]


def declared_checkpoints(nodes: list[dict[str, Any]]) -> set[str]:
    """有任何節點宣告了（含 ToolNode 這種本身就是宣告的接線）的檢查點。
    「做了沒宣告」不算：矩陣與「沒有宣告的檢查點」清單要用同一條規則。"""
    return {cp for n in nodes for cp, c in n["cells"].items() if c["state"] not in (NONE, WIRED_UNDECLARED)}


def audit_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    states = [c["state"] for n in nodes for c in n["cells"].values()]
    return {
        "wired_undeclared": states.count(WIRED_UNDECLARED),
        "undecidable": states.count(UNDECIDABLE),
    }


def undeclared_nodes(nodes: list[dict[str, Any]]) -> list[str]:
    """項目自有、沒有 `@node_io`／`mark_node` 的節點。kit 的框架節點不算在項目頭上。"""
    return [n["id"] for n in nodes if n["owner"] == "項目" and not n["declared"]]
