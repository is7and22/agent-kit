"""檢查點「有沒有做」那一欄：從程式結構推，推不出才看宣告，兩者分開標。

| 狀態 | 意思 |
|---|---|
| `wired` | 從程式看得出有接上，拿掉宣告判定不變 |
| `missing` | 該接的地方沒接：結構規則有節點沒實作、kit 的接點沒注入東西、節點的模型物件沒帶護欄層，或圖上沒有用到該用的 kit 節點 |
| `partial` | 宣告只做了一半 |
| `declared` | 只有宣告，未由結構保證 |
| `not_applicable` | 宣告刻意不做 |
| `undeclared` | 推不出也沒宣告 |

`basis` 是憑什麼判 `wired`／`missing`：`interface`（型別）、`wiring`（注入與接線）、`detected`（程式引用了，
不保證走得到）。`provider` 是那個能力由誰提供：`agent-kit` 或 `project`。

`wired` 只說有接上。實作了介面而內容是空的照樣是 `wired`，做對沒有看 `evidence`。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from dev.chat.citation import CitationGate
from dev.chat.intent_router import IntentRouter
from dev.contracts.checkpoint import CHECKPOINT_IDS, Checkpoint
from dev.contracts.doc_config import GeneratorConfig
from dev.contracts.model_guard import MASKING
from dev.contracts.node_base import EntityExtractor
from dev.graphdoc.graphread import GraphNode, read_graph
from dev.graphdoc.project import RuleNode, StructureRule
from dev.graphdoc.usage import Usage

KIT = "agent-kit"
PROJECT = "project"

Finding = dict[str, Any]

#: kit 有現成能力、圖上卻沒有用到的檢查點。什麼都沒宣告時判 `missing`，同時仍算未宣告：
#: `--require-declared` 照樣要項目說明是刻意不做還是還沒做
_ABSENT = MappingProxyType({Checkpoint.HALLUCINATION.value: "圖上沒有引用查核節點（CitationGate）"})


def _finding(state: str, basis: str | None, provider: str | None, detail: str) -> Finding:
    return {"state": state, "basis": basis, "provider": provider, "detail": detail}


def _seams(agent: Any) -> dict[str, Finding]:
    """`IntentRouter` 自己的節點一定在圖上、也貼了宣告，有沒有作用看接點有沒有注入東西。"""
    if not isinstance(agent, IntentRouter):
        return {}

    def seam(ok: bool, yes: str, no: str) -> Finding:
        return _finding("wired" if ok else "missing", "wiring", KIT, yes if ok else no)

    no_classifier = "IntentRouter 沒有注入 intent_classifier，不分類"
    scored = agent.has_intent_classifier and agent.confidence_threshold > 0
    return {
        Checkpoint.INTENT_RECOGNITION.value: seam(
            agent.has_intent_classifier, "IntentRouter 注入了 intent_classifier", no_classifier),
        Checkpoint.CONFIDENCE_SCORE.value: seam(
            scored, "IntentRouter 用信心門檻決定採不採信分類",
            "IntentRouter 的信心門檻是 0" if agent.has_intent_classifier else no_classifier),
        Checkpoint.GUARDRAILS.value: seam(
            agent.has_turn_interceptors, "IntentRouter 注入了 turn_interceptors",
            "IntentRouter 沒有注入 turn_interceptors，攔截節點什麼都不攔"),
    }


def _from_node(cp: str, fn: Any, facts: Mapping[str, Any], usage: Usage) -> Finding | None:
    """一個節點從程式看得出來的。看不出來回 None。"""
    if cp == Checkpoint.TOOL_CALLING.value and facts["tools"]:
        return _finding("wired", "wiring", KIT, "節點拿到工具（ToolNode 或 grant_tools）")
    if cp == Checkpoint.LONG_TERM_MEMORY.value and usage.granted:
        return _finding("wired", "wiring", KIT, "節點拿到 grant() 發放的長期記憶")
    if cp == Checkpoint.ENTITY_EXTRACTION.value and isinstance(fn, EntityExtractor):
        return _finding("wired", "interface", KIT, "節點繼承 EntityExtractor")
    if cp == Checkpoint.HALLUCINATION.value and isinstance(fn, CitationGate):
        return _finding("wired", "interface", KIT, "節點繼承 CitationGate")
    # kit 的確認閘門一定引用 interrupt，有沒有東西要確認看不出來，所以只算項目的節點
    if cp == Checkpoint.HUMAN_IN_THE_LOOP.value and usage.interrupts and facts["owner"] != "kit":
        return _finding("wired", "detected", PROJECT, "節點的程式引用 interrupt()")
    if cp == Checkpoint.GUARDRAILS.value and (parts := _shared_parts([usage])):
        return _finding("wired", "wiring", KIT, f"節點的模型物件帶了護欄層（{'、'.join(parts)}）")
    return None


def _shared_parts(usages: Iterable[Usage]) -> list[str]:
    """這些節點看得到的每個模型物件都掛了的那幾樣。"""
    guards = [set(g) for u in usages for g in u.guards]
    return sorted(set.intersection(*guards)) if guards else []


def _model_guard_gap(usages: Mapping[str, Usage]) -> tuple[Finding, list[str]] | None:
    """有的模型物件帶了護欄層（或遮罩）、有的沒帶：沒帶的那幾個就是繞過去的路，不能因為別的節點帶了
    而算有接上。輸出檢查只掛在部分模型上是正常用法，不算。"""
    every = [g for u in usages.values() for g in u.guards]
    if not any(every):
        return None
    masked = any(MASKING in g for g in every)
    bare = [i for i, u in usages.items() if any(not g or (masked and MASKING not in g) for g in u.guards)]
    if not bare:
        return None
    what = MASKING if masked else "護欄層"
    return _finding("missing", "wiring", KIT, f"有的模型物件帶了{what}，這些節點有沒帶的：{'、'.join(bare)}"), bare


def _blind_spot(f: Mapping[str, Any], effects: Mapping[str, str | None]) -> str | None:
    """條件看得到的資料不齊時，缺的是什麼。條件說不適用可能只是因為沒宣告。"""
    if not f["declared"]:
        return "沒有 @node_io"
    unknown = [t for t in f["tools"] if not effects.get(t)]
    return f"工具 {'、'.join(unknown)} 沒有宣告副作用" if unknown else None


def rule_results(rules: Sequence[StructureRule], nodes: Sequence[GraphNode], facts: Sequence[Mapping[str, Any]],
                 tools: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """`nodes` 要給子圖全部展開的節點。資料不齊而條件說不適用的節點，沒實作就算沒守住。"""
    effects = {t["name"]: t["effect"] for t in tools}
    rows = []
    for rule in rules:
        hit = []
        for node, f in zip(nodes, facts, strict=True):
            if f["owner"] == "kit":
                continue
            seen = RuleNode(f["flow"], f["kind"], tuple(f["tools"]),
                            frozenset(e for e in map(effects.get, f["tools"]) if e),
                            tuple(f["reads"]), tuple(f["writes"]))
            ok = isinstance(node.fn, rule.interface)
            if rule.applies(seen):
                hit.append({"node": node.id, "ok": ok, "why": None if ok else "沒有實作"})
            elif not ok and (missing := _blind_spot(f, effects)):
                hit.append({"node": node.id, "ok": False, "why": f"{missing}，看不出適不適用"})
        from_kit = rule.interface.__module__.startswith("dev.")
        rows.append({"checkpoint": rule.checkpoint.value, "interface": rule.interface.__qualname__,
                     "condition": rule.condition, "provider": KIT if from_kit else PROJECT, "nodes": hit})
    return rows


def _rule_finding(row: Mapping[str, Any]) -> Finding:
    bad = [f"{n['node']} {n['why']}" for n in row["nodes"] if not n["ok"]]
    text = f"規則「{row['condition']}」要實作 {row['interface']}"
    if not row["nodes"]:
        return _finding("missing", "interface", row["provider"], f"{text}：沒有選到任何節點")
    if bad:
        return _finding("missing", "interface", row["provider"], f"{text}：{'、'.join(bad)}")
    return _finding("wired", "interface", row["provider"], f"{text}：{len(row['nodes'])} 個節點都有")


def _fill_cells(nodes: Sequence[GraphNode], facts: Sequence[dict[str, Any]], usages: Mapping[str, Usage],
                seams: Mapping[str, Finding], rules: Sequence[Mapping[str, Any]]) -> None:
    ruled: dict[tuple[str, str], list[Finding]] = {}
    for row in rules:
        for n in row["nodes"]:
            ruled.setdefault((n["node"], row["checkpoint"]), []).append(_finding(
                "wired" if n["ok"] else "missing", "interface", row["provider"],
                f"實作了 {row['interface']}" if n["ok"] else f"{n['why']}（規則要 {row['interface']}）"))
    for node, f in zip(nodes, facts, strict=True):
        for cp, cell in f["cells"].items():
            found = [x for x in ruled.get((node.id, cp), []) if x["state"] == "missing"]
            found += ruled.get((node.id, cp), [])
            inferred = _from_node(cp, node.fn, f, usages.get(node.id, Usage()))
            if inferred:
                found.append(inferred)
            if cp in f["checkpoints"]:
                if f["owner"] == "kit" and cp in seams:
                    found.append(seams[cp])
                said = cell["reason"] or "只有節點上的宣告"
                if cp == Checkpoint.GUARDRAILS.value and f["guardrails"]:
                    said = f"節點自己宣告是 {'、'.join(f['guardrails'])} 的執行點"
                found.append(_finding("declared", None, None, said))
            if cp == Checkpoint.GUARDRAILS.value and not all(usages.get(node.id, Usage()).guards):
                found.append(_finding("missing", "wiring", KIT, "節點的模型物件沒有帶護欄層"))
            cell["structure"] = found[0] if found else _finding("none", None, None, "")


def _from_graph(agent: Any, compiled: Any) -> dict[str, Finding]:
    """不在單一節點上的：整張圖編進了什麼。"""
    found: dict[str, Finding] = {}
    schema = getattr(getattr(compiled, "builder", None), "state_schema", None)  # 動態取值：只有 StateGraph 編的圖有
    if schema is not None:
        found[Checkpoint.STATE_MANAGEMENT.value] = _finding(
            "wired", "wiring", PROJECT, f"StateGraph 的 state 是 {schema.__name__}")
    if isinstance(getattr(compiled, "checkpointer", None), BaseCheckpointSaver):  # 動態取值：同上
        found[Checkpoint.SHORT_TERM_MEMORY.value] = _finding(
            "wired", "wiring", PROJECT, "圖編進了注入的 checkpointer（產生文件時是建圖 hook 給的）")
    if getattr(compiled, "store", None) is not None:  # 動態取值：同上
        found[Checkpoint.LONG_TERM_MEMORY.value] = _finding("wired", "wiring", PROJECT, "圖編進了注入的 store")
    # 節點表只展開一層子圖，查核節點可能在更裡面
    gates = [n.id for n in read_graph(compiled, xray=True)[0] if isinstance(n.fn, CitationGate)]
    if gates:
        found[Checkpoint.HALLUCINATION.value] = _finding(
            "wired", "interface", KIT, f"引用查核節點（CitationGate）：{'、'.join(gates)}")
    if isinstance(agent, IntentRouter) and agent.has_callbacks:
        found[Checkpoint.OBSERVABILITY.value] = _finding(
            "wired", "wiring", KIT, "IntentRouter 注入了 callbacks，每一輪都帶進 graph config")
    return found


def _item(cp: str, config: GeneratorConfig, facts: Sequence[Mapping[str, Any]], graph: Mapping[str, Finding],
          rules: Sequence[Mapping[str, Any]], gap: tuple[Finding, list[str]] | None) -> dict[str, Any]:
    """一個檢查點的結論。先看沒守住的規則與護欄層的缺口（`gap`），再看自認只做一半，再看結構，最後才是其他宣告。"""
    cells = [(f["id"], f["cells"][cp]["structure"]) for f in facts]
    ruled = [_rule_finding(r) for r in rules if r["checkpoint"] == cp]
    off = next((c for c in config.non_node_checkpoints if c.checkpoint == cp), None)
    skipped = next((c for c in config.not_applicable_checkpoints if c.checkpoint == cp), None)
    partial = next((c for c in config.partial_checkpoints if c.checkpoint == cp), None)

    def of(state: str) -> list[Finding]:
        return [c for _, c in cells if c["state"] == state]

    broken = [r for r in ruled if r["state"] == "missing"] + ([gap[0]] if gap else [])
    wired = [r for r in ruled if r["state"] == "wired"] + ([graph[cp]] if cp in graph else []) + of("wired")
    if broken:
        said = {**broken[0], "detail": "；".join(b["detail"] for b in broken)}
    elif partial:
        said = _finding("partial", None, None, partial.pending)
    elif wired:
        said = wired[0]
    elif skipped:
        said = _finding("not_applicable", None, None, skipped.reason)
    elif off or of("declared"):
        said = _finding("declared", None, None, off.where if off else of("declared")[0]["detail"])
    elif of("missing"):
        said = of("missing")[0]
    elif cp in _ABSENT:
        said = _finding("missing", "interface", KIT, _ABSENT[cp])
    else:
        said = _finding("undeclared", None, None, "")
    bad = [n["node"] for r in rules if r["checkpoint"] == cp for n in r["nodes"] if not n["ok"]]
    where = (list(dict.fromkeys([*bad, *(gap[1] if gap else [])])) if broken
             else [i for i, c in cells if c["state"] == said["state"]])
    blocked = next((c for c in config.unverifiable_checkpoints if c.checkpoint == cp), None)
    return {
        "checkpoint": cp,
        "structure": {**said, "nodes": where},
        "unverifiable": {"category": blocked.category, "reason": blocked.reason} if blocked else None,
    }


def add_structure(checkpoints: dict[str, Any], agent: Any, compiled: Any, config: GeneratorConfig,
                  rows: list[dict[str, Any]], nodes: Sequence[GraphNode], facts: Sequence[dict[str, Any]],
                  usages: Mapping[str, Usage]) -> None:
    """替每個格子補 `structure`，替 `checkpoints` 補 `items`、`rules`、`conflicts`，並把結構推得出的
    從 `undeclared` 拿掉。其餘既有欄位不動。`rows` 是 `rule_results` 的結果。"""
    _fill_cells(nodes, facts, usages, _seams(agent), rows)
    graph = _from_graph(agent, compiled)
    gap = _model_guard_gap(usages)
    if parts := _shared_parts(usages.values()):
        graph[Checkpoint.GUARDRAILS.value] = _finding(
            "wired", "wiring", KIT, f"看得到的模型物件都帶了護欄層（{'、'.join(parts)}）")
    items = [_item(cp, config, facts, graph, rows, gap if cp == Checkpoint.GUARDRAILS.value else None)
             for cp in CHECKPOINT_IDS]
    state = {i["checkpoint"]: i["structure"]["state"] for i in items}
    checkpoints["items"] = items
    checkpoints["rules"] = rows
    checkpoints["conflicts"] = [c.checkpoint for c in config.not_applicable_checkpoints
                                if state[c.checkpoint] == "wired"]
    # 模型沒帶護欄層或沒掛引用查核、也沒有任何宣告時是 `missing`，照舊算未宣告，`--require-declared` 才不會因此少擋
    ruled = {r["checkpoint"] for r in rows}
    checkpoints["undeclared"] = [cp for cp in checkpoints["undeclared"]
                                 if state[cp] == "undeclared" or (state[cp] == "missing" and cp not in ruled)]


def rule_errors(facts: Mapping[str, Any]) -> list[str]:
    """沒守住的結構規則，一條一行。項目有登記規則才可能有。"""
    return [f"結構規則沒守住：{found['detail']}"
            for found in map(_rule_finding, facts["checkpoints"]["rules"]) if found["state"] == "missing"]
