"""節點標籤檔：流程圖上每個節點顯示什麼名字。項目宣告，kit 不從程式推導。

設定檔寫 `node_labels = "<相對路徑>.toml"`。檔的格式與解析在 `dev.manifest.labels`（正式環境產生
manifest 也讀它），graphdoc 用到的是這幾欄：

```toml
[nodes."request:collect"]   # 圖節點 id（flow 內是 flow:node，TOML 鍵要加引號）
label = "收集欄位"            # 必填：流程圖上的名字
domain = "N1"                # 選填：屬於哪個設計節點，原樣進 facts JSON，流程圖前置這個代號
group = "甲區"               # 選填：屬於哪一區。一個節點寫了，每個圖節點都要寫（`group_errors` 擋）

[routes.route_after_collect]  # 路由函式名（add_conditional_edges 的分支名，預設就是函式名）
label = "欄位齊了嗎"          # 必填：菱形裡寫要判斷什麼

[tools.read_ticket]           # 工具名（圖上工具節點裡的工具）
label = "讀單子"              # 必填：領域層寫「做了什麼」
target = "path"               # 選填：對象參數名
reported_by = ["flow:fetch"]  # 選填：回報這個工具的自寫節點（圖節點 id）；不在工具節點裡的工具必填
```

框架的節點與路由（LangChain middleware 的節點、create_agent 的路由函式，見 `dev.manifest.framework`）
不必宣告，不算未宣告；菱形用框架的預設判斷。圖上有工具節點時，工具沒寫 `[tools]` 算未宣告。

宣告了圖上沒有的節點 id 或路由函式直接 raise：改了名字而沒改標籤檔，圖上會默默少一個名字。

`group` 只在檔內有節點寫了才進 facts：一個都沒寫的檔，輸出與加這一欄之前逐字相同。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from dev.manifest.framework import ROUTE_LABELS, is_middleware_node
from dev.manifest.labels import LabelFile, check_against_graph, parse_label_file, read_label_file, reported_tools

Labels = dict[str, dict[str, dict[str, str | None]]]

#: graphdoc 讀的欄位。標籤檔其餘欄位（`parallel_group`、`emits`、`[groups]`）給 manifest 用，
#: 這裡不帶進 facts：同一份輸入的 facts 與流程圖跟解析搬家之前逐字相同
_NODE_KEYS = ("label", "domain", "group")


def _legacy(labels: LabelFile) -> Labels:
    nodes = {i: {k: entry[k] for k in _NODE_KEYS if k in entry} for i, entry in labels.nodes.items()}
    routes: dict[str, dict[str, str | None]] = {r: {"label": e["label"]} for r, e in labels.routes.items()}
    tools: dict[str, dict[str, str | None]] = {t: {"label": e["label"]} for t, e in labels.tools.items()}
    return {"nodes": nodes, "routes": routes, "tools": tools}


def parse_labels(data: Mapping[str, object], source: str) -> Labels:
    """解析後的標籤檔 → `{"nodes": {節點 id: {label, domain[, group]}}, "routes": {路由函式名: {label}}}`。
    形狀錯直接 raise，指出哪一節。解析在 `dev.manifest.labels`。"""
    return _legacy(parse_label_file(data, source))


def load_labels(
    path: Path, graph_ids: Iterable[str], routes: Iterable[str], tools: Iterable[str] | None = None
) -> Labels:
    """讀標籤檔並對照圖上的節點 id、路由函式與工具。宣告了圖上沒有的就 raise，訊息列出是哪幾個。"""
    labels = read_label_file(path)
    check_against_graph(labels, path.name, graph_ids, routes, tools)
    return _legacy(labels)


def stage_labels(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """標籤檔裡階段與脈絡要用、`flowchart` 沒帶的兩樣：`{分組 id: 顯示名稱}`（有寫 `[groups]` 時）、
    `{自寫節點回報的工具名: 領域名稱}`（有寫 `reported_by` 的）。"""
    labels = read_label_file(path)
    groups = {i: e["label"] for i, e in labels.groups.items()}
    return groups, {t: labels.tools[t]["label"] for t in reported_tools(labels)}


def _groups(nodes: Mapping[str, Mapping[str, str | None]]) -> list[dict[str, Any]]:
    """依標籤檔的順序整理區：區依第一次出現排，區內節點依標籤檔順序。"""
    groups: dict[str, list[str]] = {}
    for node_id, entry in nodes.items():
        if entry.get("group"):
            groups.setdefault(str(entry["group"]), []).append(node_id)
    return [{"name": name, "nodes": members} for name, members in groups.items()]


def flowchart_facts(structure: dict[str, Any] | None, ids: list[str], routes: list[str],
                    labels_file: str | None, labels: Labels | None,
                    tools: list[str] | None = None) -> dict[str, Any]:
    """facts JSON 的 `flowchart`。未宣告依圖上順序；`required` 為真時 `--require-declared` 擋。

    框架的節點（middleware 節點）不算未宣告；框架的路由函式沒宣告時用 `ROUTE_LABELS`。
    圖上有工具節點（`tools` 非空）才多出 `tool_labels` 與 `undeclared_tool_labels`。

    標籤檔有節點寫了 `group` 才多出 `groups`（區清單）與每個標籤的 `group`（沒寫為 null）、
    `ungrouped`（圖上沒有 group 的節點，依圖上順序）；一個都沒寫的檔不出這些鍵。"""
    nodes = labels["nodes"] if labels else {}
    route_labels = labels["routes"] if labels else {}
    grouped = any("group" in entry for entry in nodes.values())
    if grouped:
        nodes = {i: {**entry, "group": entry.get("group")} for i, entry in nodes.items()}
    facts: dict[str, Any] = {
        "labels_file": labels_file,
        "required": labels_file is not None,
        "labels": {i: nodes[i] for i in ids if i in nodes},
        "undeclared": [i for i in ids if i not in nodes and not is_middleware_node(i)],
        "route_labels": {
            r: route_labels[r]["label"] if r in route_labels else ROUTE_LABELS[r]
            for r in routes if r in route_labels or r in ROUTE_LABELS
        },
        "undeclared_routes": [r for r in routes if r not in route_labels and r not in ROUTE_LABELS],
        "graph": structure,
    }
    if tools:
        tool_labels = labels.get("tools", {}) if labels else {}
        facts["tool_labels"] = {t: tool_labels[t]["label"] for t in tools if t in tool_labels}
        facts["undeclared_tool_labels"] = [t for t in tools if t not in tool_labels]
    if grouped:
        facts["groups"] = _groups(nodes)   # load_labels 已擋掉圖上沒有的 id
        facts["ungrouped"] = [i for i in ids if not (nodes.get(i) or {}).get("group")]
    return facts
