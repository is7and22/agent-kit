"""流程圖：給人讀的那張 Mermaid。只讀 facts 的 `flowchart`。

| 圖上 | 來源 |
|---|---|
| 節點文字 | 標籤檔的 `label`（有 `domain` 時前置代號）；沒宣告用節點 id |
| 菱形 | 一個條件邊一個，文字是標籤檔 `[routes.*]` 宣告的判斷，沒宣告用路由函式名；同一節點兩組條件邊就兩個菱形 |
| 分支線上的字 | 路由函式的 `@route_labels`；沒宣告用路由鍵，鍵等於目標名時省略 |
| 開始、結束 | 每一層各一組圓角節點，有邊接到才畫 |

標籤檔寫了 `group` 時，圖下多一張節點表（節點、名稱、區）。圖本身不分區：分區呈現是各項目畫面的事。

不帶 classDef、不輸出 `&nbsp;`。Mermaid 節點 id 一律由產生器編號（`n0`、`d0`），
使用者的文字只出現在引號裡，並經 `mermaid_text` 跳脫：引號、尖括號沒跳脫時
整張圖不顯示，也沒有錯誤訊息。
"""
from __future__ import annotations

from typing import Any

from dev.graphdoc.text import NONE, table

_ESCAPES = (("#", "#35;"), ("&", "#amp;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"),
            ("|", "#124;"), ("`", "#96;"))


def mermaid_text(value: str) -> str:
    """放進 Mermaid 雙引號裡的文字。`#` 最先換：後面換出來的實體碼都以 `#` 開頭。"""
    for raw, code in _ESCAPES:
        value = value.replace(raw, code)
    return "<br/>".join(value.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def _display(node_id: str, labels: dict[str, dict[str, str | None]]) -> str:
    entry = labels.get(node_id)
    if entry is None:
        return node_id
    return f"{entry['domain']} {entry['label']}" if entry["domain"] else str(entry["label"])


class _Ids:
    """facts 的節點 id → Mermaid id，依第一次出現編號，所以輸出只隨結構變。"""

    def __init__(self) -> None:
        self.nodes: dict[str, str] = {}
        self.diamonds = 0

    def node(self, node_id: str) -> str:
        return self.nodes.setdefault(node_id, f"n{len(self.nodes)}")

    def diamond(self) -> str:
        self.diamonds += 1
        return f"d{self.diamonds - 1}"


def _referenced(level: dict[str, Any]) -> set[str]:
    ends = {e["source"] for e in level["edges"]} | {e["target"] for e in level["edges"]}
    ends |= {b["source"] for b in level["branches"]}
    return ends | {t["target"] for b in level["branches"] for t in b["targets"]}


def _arrow(label: str | None) -> str:
    return f'-->|"{mermaid_text(label)}"|' if label else "-->"


def _level(level: dict[str, Any], flow: dict[str, Any], ids: _Ids, indent: str) -> list[str]:
    labels = flow["labels"]
    used = _referenced(level)
    lines: list[str] = []
    if level["start"] in used:
        lines.append(f'{indent}{ids.node(level["start"])}(["開始"])')
    for node in level["nodes"]:
        mid = ids.node(node["id"])
        text = mermaid_text(_display(node["id"], labels))
        if "graph" in node:
            lines.append(f'{indent}subgraph {mid}["{text}"]')
            lines += _level(node["graph"], flow, ids, indent + "    ")
            lines.append(f"{indent}end")
        else:
            lines.append(f'{indent}{mid}["{text}"]')
    if level["end"] in used:
        lines.append(f'{indent}{ids.node(level["end"])}(["結束"])')
    for edge in level["edges"]:
        lines.append(f'{indent}{ids.node(edge["source"])} {_arrow(edge["label"])} {ids.node(edge["target"])}')
    for branch in level["branches"]:
        did = ids.diamond()
        question = flow["route_labels"].get(branch["route"], branch["route"])
        lines.append(f'{indent}{did}{{"{mermaid_text(question)}"}}')
        lines.append(f'{indent}{ids.node(branch["source"])} --> {did}')
        lines += [f'{indent}{did} {_arrow(t["label"])} {ids.node(t["target"])}' for t in branch["targets"]]
    return lines


def flowchart_section(flowchart: dict[str, Any]) -> list[str]:
    out = ["## 流程圖", ""]
    if flowchart["labels_file"]:
        out.append(f"節點名稱與菱形的判斷來自 `{flowchart['labels_file']}`；沒宣告的節點顯示節點 id，"
                   "沒宣告的菱形顯示路由函式名。線上的字是 `@route_labels` 的宣告。")
    else:
        out.append("設定檔沒有 `node_labels`，節點顯示節點 id，菱形顯示路由函式名。線上的字是 `@route_labels` 的宣告。")
    if flowchart["graph"] is None:
        return out + ["", "圖不是 `StateGraph` 編出來的，讀不到路由函式，沒有流程圖。"]
    body = _level(flowchart["graph"], flowchart, _Ids(), "    ")
    out += ["", "```mermaid", "flowchart TB", *body, "```"]
    if flowchart["labels_file"]:
        undeclared = "、".join(f"`{i}`" for i in flowchart["undeclared"]) or "無"
        routes = "、".join(f"`{r}`" for r in flowchart["undeclared_routes"]) or "無"
        out += ["", f"未宣告標籤的節點：{undeclared}", "", f"未宣告判斷的路由函式：{routes}"]
    if "groups" in flowchart:
        out += ["", *_group_table(flowchart)]
    return out


def _group_table(flowchart: dict[str, Any]) -> list[str]:
    """節點表：依區清單的順序逐區列，沒有區的節點（`--check` 會擋）列在最後。"""
    labels = flowchart["labels"]
    rows = [(f"`{i}`", _display(i, labels), group["name"])
            for group in flowchart["groups"] for i in group["nodes"]]
    rows += [(f"`{i}`", _display(i, labels), NONE) for i in flowchart["ungrouped"]]
    return ["### 節點與區", "", *table(["節點", "名稱", "區"], rows)]
