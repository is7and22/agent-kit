"""文件最前面的幾段，由粗到細：一句話、脈絡圖、階段圖、每階段的節點。只讀 facts。

兩張圖各守一層：脈絡圖不畫內部節點，階段圖不畫外部服務也不畫節點。
"""
from __future__ import annotations

from types import MappingProxyType
from typing import Any

from dev.graphdoc.text import NONE, UNDECLARED, code_list, mermaid_text, table

PATTERN_LABELS = MappingProxyType({
    "prompt-chaining": "依序接力（prompt chaining）",
    "routing": "分流（routing）",
    "parallelization": "平行處理（parallelization）",
    "orchestrator-workers": "總管與分工（orchestrator-workers）",
    "evaluator-optimizer": "評審與改寫（evaluator-optimizer）",
    "autonomous-agent": "自主代理（autonomous agent）",
})
KIND_LABELS = MappingProxyType({"model": "模型", "rule": "規則", "tool": "工具", "mixed": "混合", "none": "無"})
_EXTERNAL_KINDS = MappingProxyType({"tool": "工具", "capability": "能力", "external_call": "對外資料流"})
_STAGE_SOURCES = MappingProxyType({
    "group": "階段依標籤檔的區（`group`）。",
    "phase": "標籤檔沒有分區，階段依節點宣告的 `phase`。",
    "flow": "標籤檔沒有分區，階段依 flow：進 flow 之前、每個 flow、離開 flow 之後。",
    "whole": "標籤檔沒有分區，整張圖算一個階段。",
})


def _summary(f: dict[str, Any]) -> list[str]:
    out = ["## 一句話", "", f["context"]["summary"] or f"{UNDECLARED}（設定檔的 `[context]` 沒有 `summary`）。"]
    if f["pattern"]:
        out += ["", f"代理模式：{PATTERN_LABELS[f['pattern']]}"]
    return out


def _context(f: dict[str, Any]) -> list[str]:
    ctx = f["context"]
    lines = ["```mermaid", "flowchart LR", f'    agent["{mermaid_text(f["title"])}"]']
    rows: list[tuple[str, str, str | None]] = []
    for key, prefix, what, shape, arrow in (
        ("inputs", "i", "輸入", ('(["', '"])'), "{0} --> agent"),
        ("outputs", "o", "輸出", ('(["', '"])'), "agent --> {0}"),
        ("externals", "x", "外部服務", ('("', '")'), "agent <--> {0}"),
    ):
        for n, item in enumerate(ctx[key]):
            mid = f"{prefix}{n}"
            lines.append(f"    {mid}{shape[0]}{mermaid_text(item['name'])}{shape[1]}")
            lines.append("    " + arrow.format(mid))
            rows.append((what, item["name"], item["note"]))
    out = ["## 脈絡", "", *lines, "```", ""]
    out += table(["類別", "名稱", "說明"], rows) if rows else ["輸入、輸出與外部服務都沒有宣告，也推不出來。"]
    if ctx["undeclared"]:
        out += ["", "程式裡有、脈絡沒宣告的外部服務：", ""]
        out += [f"- `{e['name']}`（{_EXTERNAL_KINDS[e['kind']]}）" for e in ctx["undeclared"]]
    if ctx["unmatched"]:
        out += ["", f"脈絡宣告了、從程式推不出來的：{code_list(ctx['unmatched'])}"]
    return out


def _stage_chart(stages: dict[str, Any]) -> list[str]:
    drawn = [s for s in stages["items"] if not s["failure"]]
    mids = {s["id"]: f"s{n}" for n, s in enumerate(drawn)}
    failure = stages["failure"]
    origins = failure["from"] if failure else []
    framed = len(origins) > 1   # 失敗來自好幾個階段時，整個框拉一條線出去
    pad = "        " if framed else "    "
    lines = ["```mermaid", "flowchart TB"]
    if framed:
        lines.append('    subgraph flow["流程"]')
    for s in drawn:
        left, right = ('{{"', '"}}') if s["routing"] else ('["', '"]')
        lines.append(f"{pad}{mids[s['id']]}{left}{mermaid_text(s['name'])}{right}")
    for e in stages["edges"]:
        arrow = "-.->" if e["kind"] == "loop" else "-->"
        label = f'|"{mermaid_text(e["label"])}"|' if e["label"] else ""
        lines.append(f"{pad}{mids[e['source']]} {arrow}{label} {mids[e['target']]}")
    if framed:
        lines.append("    end")
    if failure:
        lines.append('    failed(["失敗"])')
        if origins:
            lines.append(f'    {"flow" if framed else mids[origins[0]]} -->|"失敗"| failed')
        lines += [f"    failed --> {mids[s]}" for s in failure["to"]]
    return [*lines, "```"]


def _stages(f: dict[str, Any]) -> list[str]:
    stages = f["stages"]
    out = ["## 階段", "", _STAGE_SOURCES[stages["source"]] + "虛線是迴圈，六角形是分流。", "",
           *_stage_chart(stages)]
    failure = stages["failure"]
    if failure:
        names = {s["id"]: s["name"] for s in stages["items"]}
        origins = "、".join(names[s] for s in failure["from"]) or NONE
        out += ["", f"會走到失敗的階段：{origins}。失敗節點：{code_list(failure['nodes'])}"
                + ("" if failure["source"] == "declared" else "（依節點名推的，設定檔沒有 `failure_nodes`）")]
    return out


def _stage_nodes(f: dict[str, Any]) -> list[str]:
    nodes = {n["id"]: n for n in f["nodes"]}
    labels = f["flowchart"]["labels"]
    out = ["## 各階段的節點", "",
           "種類後面標「宣告」的是設定檔寫的，其餘從程式推出來；「無」是推不出也沒宣告。"]
    for stage in f["stages"]["items"]:
        out += ["", f"### {stage['name']}", ""]
        if stage["note"]:
            out += [stage["note"], ""]
        rows = []
        for i in stage["nodes"]:
            n = nodes[i]
            does = n["summary"] or (labels.get(i) or {}).get("label") or n["label"]
            if does is None and n["owner"] == "項目":
                does = UNDECLARED
            kind = KIND_LABELS[n["kind"]] + ("（宣告）" if n["kind_source"] == "declared" else "")
            rows.append((f"`{i}`", does, kind, code_list(n["prompts"])))
        out += table(["節點", "做什麼", "種類", "提示詞"], rows)
    if f["kind_conflicts"]:
        out += ["", "種類的宣告與程式不一致（以程式為準）：", ""]
        out += [f"- `{c['node']}`：宣告{KIND_LABELS[c['declared']]}，程式是{KIND_LABELS[c['inferred']]}"
                for c in f["kind_conflicts"]]
    return out


def overview_sections(facts: dict[str, Any]) -> list[list[str]]:
    return [_summary(facts), _context(facts), _stages(facts), _stage_nodes(facts)]
