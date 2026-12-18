"""脈絡：把 agent 當黑箱，外面有什麼。宣告來自設定檔的 `[context]`，能推的推出來比對。

推得出的外部服務有三種：工具（純畫面的 `effect = ui` 不算）、能力（`@requires_capability`）、
對外資料流（`ExternalDataFlow`）。沒宣告外部服務時直接用推出來的；有宣告時，兩邊對不上的列在
`undeclared`（推得出、沒宣告）與 `unmatched`（宣告了、推不出），不擋 CI。

輸入輸出沒宣告、而圖的 state 有 `messages` 時，當成對話：使用者訊息進、回答出。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dev.contracts.capability import Capability
from dev.contracts.doc_config import AgentContext, ContextItem
from dev.graphdoc.usage import Usage

_CAPABILITY_NOTES = ((Capability.LONG_TERM_MEMORY.value, "長期記憶"),)


def inferred_externals(tools: Sequence[Mapping[str, Any]], reported: Mapping[str, str],
                       nodes: Sequence[Mapping[str, Any]], usages: Mapping[str, Usage]) -> list[dict[str, Any]]:
    """從程式推得出的外部服務，依工具、能力、對外資料流排。名稱重複的只留第一個。"""
    rows = [(t["name"], "tool", t["description"]) for t in tools if t["effect"] != "ui"]
    rows += [(name, "tool", label) for name, label in reported.items()]
    used = {c for n in nodes for c in n["capabilities"]}
    rows += [(cap, "capability", note) for cap, note in _CAPABILITY_NOTES if cap in used]
    rows += [(f.provider, "external_call", f"送出{f.sends}：{f.why}")
             for n in nodes for f in usages.get(n["id"], Usage()).flows]
    found: dict[str, dict[str, Any]] = {}
    for name, kind, note in rows:
        found.setdefault(name, {"name": name, "kind": kind, "note": note})
    return list(found.values())


def _items(declared: tuple[ContextItem, ...], default: tuple[str, str] | None) -> list[dict[str, str]]:
    if declared:
        return [{"name": i.name, "note": i.note, "source": "declared"} for i in declared]
    return [{"name": default[0], "note": default[1], "source": "inferred"}] if default else []


def context_facts(context: AgentContext, inferred: list[dict[str, Any]], compiled: Any) -> dict[str, Any]:
    chat = "messages" in (getattr(compiled, "channels", None) or {})  # 動態取值：不是 LangGraph 的圖沒有 channels
    covered = [name for e in context.externals for name in e.covered]
    known = {e["name"] for e in inferred}
    if context.externals:
        externals = [{"name": e.name, "note": e.note, "source": "declared", "covers": list(e.covered)}
                     for e in context.externals]
    else:
        externals = [{"name": e["name"], "note": e["note"], "source": "inferred", "covers": [e["name"]]}
                     for e in inferred]
    return {
        "summary": context.summary,
        "inputs": _items(context.inputs, ("使用者訊息", "對話的一則訊息") if chat else None),
        "outputs": _items(context.outputs, ("回答", "回給使用者的訊息") if chat else None),
        "externals": externals,
        "undeclared": [e for e in inferred if e["name"] not in covered] if context.externals else [],
        "unmatched": [name for name in dict.fromkeys(covered) if name not in known],
    }
