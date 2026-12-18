"""facts → markdown。只讀 facts，不碰 agent：文件與 facts JSON 因此不會各說各話。"""
from __future__ import annotations

from typing import Any

from dev.contracts.checkpoint import CHECKPOINT_LABELS
from dev.graphdoc.diagrams import component_mermaid
from dev.graphdoc.flowchart import flowchart_section
from dev.graphdoc.overview import overview_sections
from dev.graphdoc.project import GraphDocProject
from dev.graphdoc.nodes import audit_counts, matrix_columns
from dev.graphdoc.text import NONE, UNDECIDABLE, UNDECLARED, cell, code_list, table
from dev.graphdoc.tools import effect_label

HEADER = "<!-- 由 dev.graphdoc 產生，請勿手動編輯；改宣告後重跑產生器 -->"


def _cp(cp: str) -> str:
    number, name = CHECKPOINT_LABELS[cp]
    return f"{number} {name}"


def _sources(f: dict[str, Any]) -> list[str]:
    return ["## 一、人工宣告來源", "", *table(["檔案", "宣告什麼"],
            [(f"`{s['path']}`", s["declares"]) for s in f["sources"]])]


def _prompts(f: dict[str, Any]) -> list[str]:
    out = ["## 二、System Prompt 指紋", "",
           "只列 sha256 前 16 碼與行數，不印原文。這是登記數，不是掃描數：沒登記的 prompt 不會出現。",
           "評估狀態讀提示詞鎖檔，只有提示詞檔有；模組常數與沒有登記鎖檔時是「—」。", ""]
    if not f["prompts"]:
        return out + ["無登記。"]
    return out + table(["Prompt", "來源", "SHA256（前 16 碼）", "行數", "評估狀態"],
                       [(f"`{p['name']}`", f"`{p['module']}`", f"`{p['sha256']}`", p["lines"],
                         p["status"]) for p in f["prompts"]])


def _node_cell(node: dict[str, Any], key: str) -> object:
    if not node["declared"] and node["owner"] == "項目":
        return UNDECLARED
    if key == "reads":
        return code_list(node["reads"])
    if key == "writes":
        return "、".join(f"`{k}`（{v}）" if v else f"`{k}`" for k, v in node["writes"].items()) or NONE
    if key == "summary":
        return node["summary"] or node["label"]
    return node[key]


def _matrix(f: dict[str, Any]) -> list[str]:
    nodes = f["nodes"]
    cols = matrix_columns(nodes)
    rows = [
        (f"`{n['id']}`", n["owner"], _node_cell(n, "summary"), _node_cell(n, "reads"),
         _node_cell(n, "writes"), code_list(n["tools"]), *(n["cells"][cp]["state"] for cp in cols))
        for n in nodes
    ]
    out = ["## 三、節點 × 檢查點", "", "### 3.1 矩陣", "",
           *table(["節點", "歸屬", "說明", "讀", "寫", "工具", *(_cp(c) for c in cols)], rows), ""]
    counts = audit_counts(nodes)
    out.append(f"稽核計數：做了沒宣告 {counts['wired_undeclared']}、無法判定 {counts['undecidable']}。"
               "這兩個數字不擋 `--check`；未宣告的節點由 `--require-declared` 擋。")
    reasons = [(f"`{n['id']}`", _cp(cp), n["cells"][cp]["reason"])
               for n in nodes for cp in cols if n["cells"][cp]["state"] == UNDECIDABLE]
    out += ["", "#### 無法判定的原因", ""]
    out += table(["節點", "檢查點", "原因"], reasons) if reasons else ["無。"]
    out += ["", "「無法判定」是宣告了但靜態看不出有沒有兌現；「未宣告」是沒寫。兩者不同，前者不擋 CI。"]
    return out


def _off_node(f: dict[str, Any]) -> list[str]:
    cps = f["checkpoints"]
    out = ["", "### 3.2 非節點層級的檢查點", "", "#### 有做，實作不在節點上", ""]
    out += table(["檢查點", "實作位置", "標準出處"],
                 [(_cp(c["checkpoint"]), c["where"], c["standard"]) for c in cps["non_node"]]) \
        if cps["non_node"] else ["無宣告。"]
    out += ["", "#### 刻意不做", ""]
    out += table(["檢查點", "理由"], [(_cp(c["checkpoint"]), c["reason"]) for c in cps["not_applicable"]]) \
        if cps["not_applicable"] else ["無宣告。"]
    out += ["", "#### 只做了一半", ""]
    out += table(["檢查點", "缺的那一半"], [(_cp(c["checkpoint"]), c["pending"]) for c in cps["partial"]]) \
        if cps["partial"] else ["無宣告。"]
    out += ["", "### 3.3 沒有宣告的檢查點", "",
            "數的是宣告，不是實作：沒有宣告不等於沒有做，是哪一種要人看過才知道。", ""]
    out += [f"- {_cp(c)}" for c in cps["undeclared"]] or ["無。"]
    return out


def _invariants(f: dict[str, Any]) -> list[str]:
    rows = f["invariants"]
    violated = [r for r in rows if r["status"] == "VIOLATED"]
    out = ["## 四、不變量", "", "### 4.1 已知違反的不變量", "",
           "VIOLATED 本身不擋 CI；同一條上次 PASS、這次 VIOLATED 才算回歸，`--check` 會紅。", ""]
    out += table(["ID", "斷言", "細節"], [(f"`{r['id']}`", r["statement"], r["detail"]) for r in violated]) \
        if violated else [f"本次評估 {len(rows)} 條，無 VIOLATED。"]
    out += ["", "### 4.2 不變量報告", ""]
    if not rows:
        return out + ["沒有不變量檔。"]
    out += table(["ID", "檢查方式", "狀態", "覆蓋層級", "需求規則", "斷言"],
                 [(f"`{r['id']}`", r["check"], r["status"], r["coverage"],
                   code_list(r["requirements"]), r["statement"]) for r in rows])
    out += ["", "每條實際驗到什麼：", ""]
    out += [f"- `{r['id']}`（{r['coverage']}）：{r['verifies']}" for r in rows]
    return out


def _coverage(f: dict[str, Any]) -> list[str]:
    cov = f["requirement_coverage"]
    out = ["", "### 4.3 需求覆蓋率", ""]
    if not cov["declared"]:
        return out + ["需求文件未宣告，算不出覆蓋率。這不是「全部覆蓋」。"]
    out.append(f"需求文件 `{cov['doc']}` 有 {len(cov['rules'])} 條規則，"
               f"不變量引用 {len(cov['covered'])} 條。")
    out += ["", f"- 沒有不變量引用：{code_list(cov['uncovered'])}",
            f"- 不變量引用了、文件裡找不到：{code_list(cov['unknown'])}"]
    return out


def _slots(f: dict[str, Any]) -> list[str]:
    out = ["## 五、Slot", ""]
    if not f["slots"]:
        return out + ["無。"]
    for group in f["slots"]:
        out += [f"### `{group['flow']}`", ""]
        out += table(["Slot", "必填", "解析方式", "說明"],
                     [(f"`{s['name']}`", "必填" if s["required"] else "可選", f"`{s['resolution']}`",
                       s["description"]) for s in group["slots"]])
        out.append("")
    return out[:-1]


def _tools(f: dict[str, Any]) -> list[str]:
    tools = f["tools"]
    out = ["## 六、Tool", "", "### 6.1 語意（`@domain_tool(effect=)`）", ""]
    if not tools:
        return out + ["無。"]
    out += table(["Tool", "副作用", "使用節點"],
                 [(f"`{t['name']}`", effect_label(t), code_list(t["used_by"])) for t in tools])
    out += ["", "### 6.2 契約（args schema）", ""]
    out += table(["Tool", "Args", "Required", "說明"],
                 [(f"`{t['name']}`", code_list(t["args"]), code_list(t["required"]),
                   t["description"] or t["missing"]) for t in tools])
    return out


def _errors(f: dict[str, Any]) -> list[str]:
    out = ["## 七、錯誤處理", "", "只列宣告與圖讀得到的兩項，不掃 `except`。", ""]
    rows: list[tuple[object, ...]] = [
        (f"`{t['name']}`（tool）", t["on_error"] or UNDECLARED, t["on_validation_error"] or UNDECLARED)
        for t in f["tools"]]
    out += table(["失敗點", "例外", "參數驗證失敗"], rows) if rows else ["沒有 tool。"]
    ge = f["graph_errors"]
    out += ["", f"- graph 外層：{ge['outer'] or '未宣告（不是 IntentRouter）'}"]
    retries = "、".join(f"`{r['node']}`（最多 {r['max_attempts']} 次）" for r in ge["retries"])
    out.append(f"- 節點 retry（`add_node(retry_policy=)`）：{retries or '無'}")
    return out


def _llm(f: dict[str, Any]) -> list[str]:
    out = ["## 八、LLM 角色", ""]
    if f["llm_roles"] is None:
        return out + [f"{UNDECLARED}：項目沒有提供 `llm_roles`。"]
    return out + table(["角色", "Provider", "Model", "Temp", "Timeout"],
                       [(f"`{r['role']}`" , cell(r["provider"]),
                         f"`{r['model']}`" if r["model"] else NONE, cell(r["temperature"]),
                         f"{r['timeout']}s" if r["timeout"] is not None else NONE)
                        for r in f["llm_roles"]])


def _guardrails(f: dict[str, Any]) -> list[str]:
    out = ["## 九、護欄政策", ""]
    g = f["guardrails"]
    if g is None:
        return out + [f"{UNDECLARED}：項目沒有提供 `guardrail_policies`。"]
    out += table(["政策", "Rail", "指法", "標準出處"],
                 [(f"`{p['name']}`", p["rail"], p["locator"], p["standard"]) for p in g["policies"]])
    return out + ["", f"沒有任何政策的 rail：{code_list(g['rails_without_policy'])}"]


def _components(f: dict[str, Any]) -> list[str]:
    out = ["## 十、元件圖", ""]
    if not f["components"]:
        return out + ["agent 不是 `FlowGraphs`，沒有具名 flow 可畫。"]
    effects = {t["name"]: effect_label(t) for t in f["tools"]}
    for comp in f["components"]:
        out += [f"### `{comp['flow']}`", "", *component_mermaid(comp, effects), ""]
    return out[:-1]


def _intents(f: dict[str, Any]) -> list[str]:
    out = ["## 十一、Intent 設定與 Flow 清單", "", f"- Flows：{code_list(f['flows'])}"]
    i = f["intents"]
    if i is None:
        return out + ["- Intent 設定：不是 IntentRouter，無。"]
    return out + [
        f"- Default flow：`{i['default_flow']}`",
        f"- 信心門檻 {i['confidence_threshold']}；後備 margin 門檻 {i['fallback_margin_threshold']}；"
        f"表單內離開門檻 {i['escape_confidence_threshold']}（margin {i['escape_margin_threshold']}）",
        f"- LLM 後備分類器：{'有' if i['has_llm_fallback'] else '無'}",
    ]


def render(facts: dict[str, Any], project: GraphDocProject) -> str:
    parts: list[list[str]] = [
        [HEADER, "", f"# {facts['title']}：agent 說明文件"],
        *overview_sections(facts),
        _sources(facts), _prompts(facts), _matrix(facts) + _off_node(facts),
        _invariants(facts) + _coverage(facts), _slots(facts), _tools(facts), _errors(facts),
        _llm(facts), _guardrails(facts), _components(facts), _intents(facts),
    ]
    for section in project.sections:
        parts.append([f"## 擴充：{section.title}", "", *section.render(facts["extensions"][section.key])])
    parts.append(flowchart_section(facts["flowchart"]))
    parts.append(["## 附錄：原始 LangGraph 圖（xray=1）", "", "```mermaid", facts["raw_graph"].rstrip(), "```"])
    return "\n\n".join("\n".join(p) for p in parts) + "\n"
