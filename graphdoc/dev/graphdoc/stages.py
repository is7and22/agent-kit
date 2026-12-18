"""階段圖的資料：節點依區分成幾個階段，節點圖的邊收成階段之間的邊。

階段怎麼分，依序取第一個有的：

| `source` | 條件 | 階段 |
|---|---|---|
| `group` | 標籤檔寫了 `group` | 一區一個，依標籤檔順序；沒寫區的節點收在最後的「未分區」 |
| `phase` | 每個節點都宣告了 `phase` | 一個 phase 一個，依流程走向 |
| `flow` | agent 由具名 flow 組成（`FlowGraphs`） | 進 flow 之前、每個 flow 各一、離開 flow 之後 |
| `whole` | 都沒有 | 整張圖一個 |

收邊的規則：

- 同一對階段只留一條；方向相反的是另一條，所以「評審沒過回到改寫」不會被併掉
- 走回前面階段的邊標 `loop`；迴圈整個在一個階段裡的，畫成該階段指到自己的 `loop`
- 到失敗節點的邊不進 `edges`，全部收成 `failure` 一筆
- 一組條件邊通往兩個以上的階段（不算迴圈與失敗），來源階段的 `routing` 為真
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from dev.contracts.doc_config import GeneratorConfig

_START, _END = "__start__", "__end__"
#: 沒宣告 `failure_nodes` 時，節點名拆開後含這些字、而且後面不再接別的節點的，當成失敗節點
_FAILURE_WORDS = frozenset({"fail", "failed", "failure", "error"})


@dataclass(frozen=True)
class _Edge:
    source: str
    target: str
    label: str | None
    branch: int | None   # 同一組條件邊同號；一般的邊是 None


def _is_pseudo(node_id: str) -> bool:
    return node_id.rpartition(":")[2] in (_START, _END)


def _raw_edges(level: Mapping[str, Any]) -> list[_Edge]:
    """攤平各層的邊。子圖節點換成它的開始（當目標）或結束（當來源）。"""
    subs = {n["id"] for n in level["nodes"] if "graph" in n}

    def src(i: str) -> str:
        return f"{i}:{_END}" if i in subs else i

    def dst(i: str) -> str:
        return f"{i}:{_START}" if i in subs else i

    out = [_Edge(src(e["source"]), dst(e["target"]), e["label"], None) for e in level["edges"]]
    for b in level["branches"]:
        out += [_Edge(src(b["source"]), dst(t["target"]), t["label"], id(b)) for t in b["targets"]]
    for node in level["nodes"]:
        if "graph" in node:
            out += _raw_edges(node["graph"])
    return out


def _leaf_edges(structure: Mapping[str, Any]) -> list[_Edge]:
    """只剩真正節點之間的邊（來源另含整張圖的開始）：穿過子圖的開始與結束接起來。"""
    outgoing: dict[str, list[_Edge]] = {}
    for edge in _raw_edges(structure):
        outgoing.setdefault(edge.source, []).append(edge)
    found: dict[_Edge, None] = {}

    def follow(origin: str, edge: _Edge, label: str | None, branch: int | None, seen: frozenset[str]) -> None:
        label = label or edge.label
        branch = branch if branch is not None else edge.branch
        if not _is_pseudo(edge.target):
            found[_Edge(origin, edge.target, label, branch)] = None
        elif edge.target not in seen:
            for nxt in outgoing.get(edge.target, []):
                follow(origin, nxt, label, branch, seen | {edge.target})

    for source in [structure["start"], *(s for s in outgoing if not _is_pseudo(s))]:
        for edge in outgoing.get(source, []):
            follow(source, edge, None, None, frozenset())
    return list(found)


def _successors(edges: Iterable[_Edge]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in edges:
        targets = out.setdefault(e.source, [])
        if e.target not in targets:
            targets.append(e.target)
    return out


def _reachable(starts: Iterable[str], succ: Mapping[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(starts)
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack += succ.get(node, [])
    return seen


def _back_edges(roots: Iterable[str], succ: Mapping[str, list[str]]) -> set[tuple[str, str]]:
    """深度優先走一遍，指回還在走的那條路上的邊。"""
    back: set[tuple[str, str]] = set()
    done: set[str] = set()
    for root in roots:
        if root in done:
            continue
        path = [root]
        active = {root}
        pending = [iter(succ.get(root, []))]
        while path:
            target = next(pending[-1], None)
            if target is None:
                pending.pop()
                active.discard(path[-1])
                done.add(path.pop())
            elif target in active:
                back.add((path[-1], target))
            elif target not in done:
                path.append(target)
                active.add(target)
                pending.append(iter(succ.get(target, [])))
    return back


def _failure_nodes(declared: tuple[str, ...], ids: list[str], succ: Mapping[str, list[str]]) -> list[str]:
    if declared:
        unknown = [d for d in declared if not any(i == d or i.startswith(f"{d}:") for i in ids)]
        if unknown:
            raise ValueError(f"failure_nodes 寫了圖上沒有的節點 id：{unknown}；圖上的節點 id：{ids}")
        return [i for i in ids if any(i == d or i.startswith(f"{d}:") for d in declared)]
    named = {i for i in ids if _FAILURE_WORDS & set(i.rpartition(":")[2].lower().split("_"))}
    return [i for i in ids if i in named and set(succ.get(i, [])) <= named]


Stage = tuple[str, str, list[str]]   # (id, 顯示名稱, 節點 id)


def _by_group(flowchart: Mapping[str, Any], ids: list[str], names: Mapping[str, str]) -> list[Stage]:
    labels = flowchart["labels"]
    group_of: dict[str, str | None] = {}
    for i in ids:   # 節點自己沒寫區時，跟它所屬的子圖同一區
        own = (labels.get(i) or {}).get("group")
        parent = (labels.get(i.partition(":")[0]) or {}).get("group")
        group_of[i] = own or parent
    ranked = [i for g in flowchart["groups"] for i in g["nodes"] if i in group_of]
    ranked += [i for i in ids if i not in ranked]
    out = [(g["name"], names.get(g["name"], g["name"]), [i for i in ranked if group_of[i] == g["name"]])
           for g in flowchart["groups"]]
    out.append(("_ungrouped", "未分區", [i for i in ids if group_of[i] is None]))
    return [s for s in out if s[2]]


def _by_flow(nodes: list[dict[str, Any]], labels: Mapping[str, Any], edges: list[_Edge]) -> list[Stage]:
    flows = list(dict.fromkeys(n["flow"] for n in nodes if n["flow"]))
    members = {f: [n["id"] for n in nodes if n["flow"] == f] for f in flows}
    flow_of = {i: f for f, ids in members.items() for i in ids}
    outside = [n["id"] for n in nodes if not n["flow"]]
    after = _reachable(flow_of, _successors(edges))
    # 離開 flow 之後又回到入口的圖分不出前後，全部算之前
    before = [i for i in outside if i not in after] or outside
    fans = {e.branch: {flow_of[x.target] for x in edges if x.branch == e.branch and x.target in flow_of}
            for e in edges if e.branch is not None and e.source in before}
    entry = "分流" if any(len(t) > 1 for t in fans.values()) else "進入流程"
    out: list[Stage] = [("_before", entry, before)]
    out += [(f, str((labels.get(f) or {}).get("label") or f), members[f]) for f in flows]
    out.append(("_after", "收尾", [i for i in outside if i not in before]))
    return [s for s in out if s[2]]


def _by_phase(nodes: list[dict[str, Any]], edges: list[_Edge]) -> list[Stage]:
    """依流程走向排，迴圈不影響。圖上順序靠不住：提早結束的節點常常先登記。"""
    members: dict[str, list[str]] = {}
    for n in nodes:
        members.setdefault(str(n["phase"]), []).append(n["id"])
    phase_of = {i: p for p, ids in members.items() for i in ids}
    links = {(phase_of.get(e.source), phase_of.get(e.target)) for e in edges}
    finished: list[str] = []
    entered: set[str] = set()

    def visit(phase: str) -> None:
        if phase not in entered:
            entered.add(phase)
            for nxt in reversed(members):
                if (phase, nxt) in links:
                    visit(nxt)
            finished.append(phase)

    entries = {phase_of[e.target] for e in edges if e.source not in phase_of and e.target in phase_of}
    for phase in [p for p in reversed(members) if p in entries] or list(members):
        visit(phase)
    rest = [p for p in members if p not in entered]   # 從開始走不到的
    return [(p, p, members[p]) for p in [*reversed(finished), *rest]]


def _split(flowchart: Mapping[str, Any], nodes: list[dict[str, Any]], edges: list[_Edge],
           names: Mapping[str, str], has_flows: bool) -> tuple[str, list[Stage]]:
    ids = [n["id"] for n in nodes]
    if flowchart.get("groups"):
        return "group", _by_group(flowchart, ids, names)
    if nodes and all(n["phase"] for n in nodes):
        return "phase", _by_phase(nodes, edges) if edges else [
            (p, p, [n["id"] for n in nodes if n["phase"] == p])
            for p in dict.fromkeys(str(n["phase"]) for n in nodes)]
    if has_flows and any(n["flow"] for n in nodes):
        return "flow", _by_flow(nodes, flowchart["labels"], edges)
    return "whole", [("_whole", "整個流程", ids)] if ids else []


def _merged_label(edges: Iterable[_Edge]) -> str | None:
    """收成一條之後線上的字。有一條沒有字就不寫：寫了會讓人以為只有那幾種情況。"""
    labels = list(dict.fromkeys(e.label for e in edges))
    return None if not labels or None in labels else "、".join(str(x) for x in labels)


def _stage_edges(edges: list[_Edge], stage_of: Mapping[str, str], sequence: list[str],
                 entry: str) -> list[dict[str, Any]]:
    """`edges` 已經不含失敗節點。"""
    between: dict[tuple[str, str], list[_Edge]] = {}
    inside: list[_Edge] = []
    for e in edges:
        if e.source in stage_of:
            pair = (stage_of[e.source], stage_of[e.target])
            if pair[0] == pair[1]:
                inside.append(e)
            else:
                between.setdefault(pair, []).append(e)
    rank = {s: i for i, s in enumerate(sequence)}
    succ = {s: sorted((b for a, b in between if a == s), key=rank.__getitem__) for s in sequence}
    roots = sorted({stage_of[e.target] for e in edges if e.source == entry}, key=rank.__getitem__)
    back = _back_edges([*roots, *sequence], succ)

    node_succ = _successors(inside)
    node_back = _back_edges([e.target for e in edges if e.source == entry] + list(stage_of), _successors(edges))
    for e in inside:   # 迴圈整個在這一階段裡才算；繞出去再回來的由階段之間的邊表示
        if (e.source, e.target) in node_back and e.source in _reachable([e.target], node_succ):
            between.setdefault((stage_of[e.source],) * 2, []).append(e)
    return [{"source": a, "target": b, "kind": "loop" if a == b or (a, b) in back else "flow",
             "label": _merged_label(between[a, b])}
            for a, b in sorted(between, key=lambda p: (rank[p[0]], rank[p[1]]))]


def _routing(edges: list[_Edge], stage_of: Mapping[str, str], stage_edges: list[dict[str, Any]]) -> set[str]:
    forward = {(e["source"], e["target"]) for e in stage_edges if e["kind"] == "flow"}
    fans: dict[tuple[str, int], set[str]] = {}
    for e in edges:
        if e.branch is not None and e.source in stage_of:
            pair = (stage_of[e.source], stage_of[e.target])
            if pair in forward:
                fans.setdefault((pair[0], e.branch), set()).add(pair[1])
    return {stage for (stage, _), targets in fans.items() if len(targets) > 1}


def stage_facts(flowchart: Mapping[str, Any], nodes: list[dict[str, Any]], config: GeneratorConfig,
                group_names: Mapping[str, str], has_flows: bool) -> dict[str, Any]:
    """facts JSON 的 `stages`。圖讀不到結構（不是 `StateGraph` 編的）時只有階段、沒有邊。"""
    structure = flowchart["graph"]
    all_edges = _leaf_edges(structure) if structure is not None else []
    ids = [n["id"] for n in nodes]
    source, stages = _split(flowchart, nodes, all_edges, group_names, has_flows)
    unknown = sorted(set(config.stage_notes) - {s[0] for s in stages})
    if unknown:
        raise ValueError(f"stage_notes 寫了不存在的階段：{unknown}；現有的階段：{[s[0] for s in stages]}")

    failed = _failure_nodes(config.failure_nodes, ids, _successors(all_edges))
    sequence = [s[0] for s in stages]
    home = {i: s[0] for s in stages for i in s[2]}
    stage_of = {i: s for i, s in home.items() if i not in failed}
    edges = [e for e in all_edges if e.source not in failed and e.target not in failed]
    stage_edges = _stage_edges(edges, stage_of, sequence, structure["start"]) if structure is not None else []
    routing = _routing(edges, stage_of, stage_edges)

    failure = None
    if failed:
        into = {stage_of[e.source] for e in all_edges if e.source in stage_of and e.target in failed}
        onward = {stage_of[e.target] for e in all_edges if e.source in failed and e.target in stage_of}
        failure = {
            "nodes": failed,
            "source": "declared" if config.failure_nodes else "inferred",
            "from": [s for s in sequence if s in into],
            "to": [s for s in sequence if s in onward],
        }
    return {
        "source": source,
        "items": [{"id": i, "name": name, "note": config.stage_notes.get(i), "nodes": members,
                   "routing": i in routing, "failure": all(m in failed for m in members)}
                  for i, name, members in stages],
        "edges": stage_edges,
        "failure": failure,
    }
