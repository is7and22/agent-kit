"""節點標籤檔：流程圖上每個節點顯示什麼名字。項目宣告，kit 不從程式推導。

設定檔寫 `node_labels = "<相對路徑>.toml"`，該檔每個圖節點一節：

```toml
[nodes."request:collect"]   # 圖節點 id（flow 內是 flow:node，TOML 鍵要加引號）
label = "收集欄位"            # 必填：流程圖上的名字
domain = "N1"                # 選填：屬於哪個設計節點，原樣進 facts JSON，流程圖前置這個代號

[routes.route_after_collect]  # 路由函式名（add_conditional_edges 的分支名，預設就是函式名）
label = "欄位齊了嗎"          # 必填：菱形裡寫要判斷什麼
```

宣告了圖上沒有的節點 id 或路由函式直接 raise：改了名字而沒改標籤檔，圖上會默默少一個名字。
"""
from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

#: 標籤檔的兩種節，各自認得的欄位
_FIELDS = MappingProxyType({"nodes": frozenset({"label", "domain"}), "routes": frozenset({"label"})})
Labels = dict[str, dict[str, dict[str, str | None]]]


def _text(value: object, where: str, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 必須是非空字串——空的宣告與沒有宣告在圖上長得一樣")
    return value.strip()


def _section(data: Mapping[str, object], key: str, source: str) -> dict[str, dict[str, str | None]]:
    table = data.get(key, {})
    if not isinstance(table, Mapping):
        raise ValueError(f"{source} 的 {key} 必須是表格，每一項一節 [{key}.<名稱>]")
    out: dict[str, dict[str, str | None]] = {}
    for name, entry in table.items():
        where = f"{source} 的 [{key}.{name!r}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{where} 必須是表格")
        extra = sorted(set(entry) - _FIELDS[key])
        if extra:
            raise ValueError(f"{where} 有不認得的欄位 {extra}；合法欄位：{sorted(_FIELDS[key])}")
        out[name] = {"label": _text(entry.get("label"), f"{where} 的 label", required=True)}
        if "domain" in _FIELDS[key]:
            out[name]["domain"] = _text(entry.get("domain"), f"{where} 的 domain", required=False)
    return out


def parse_labels(data: Mapping[str, object], source: str) -> Labels:
    """解析後的標籤檔 → `{"nodes": {節點 id: {label, domain}}, "routes": {路由函式名: {label}}}`。
    形狀錯直接 raise，指出哪一節。"""
    unknown = sorted(set(data) - set(_FIELDS))
    if unknown:
        raise ValueError(f"{source} 有不認得的鍵 {unknown}；只認 [nodes.<節點 id>] 與 [routes.<路由函式名>]")
    return {key: _section(data, key, source) for key in _FIELDS}


def load_labels(path: Path, graph_ids: Iterable[str], routes: Iterable[str]) -> Labels:
    """讀標籤檔並對照圖上的節點 id 與路由函式。宣告了圖上沒有的就 raise，訊息列出是哪幾個。"""
    with path.open("rb") as f:
        labels = parse_labels(tomllib.load(f), path.name)
    for key, known, what in (("nodes", set(graph_ids), "節點 id"), ("routes", set(routes), "路由函式")):
        missing = sorted(set(labels[key]) - known)
        if missing:
            raise ValueError(f"{path.name} 宣告了圖上沒有的{what}：{missing}；圖上的{what}：{sorted(known)}")
    return labels


def flowchart_facts(structure: dict[str, Any] | None, ids: list[str], routes: list[str],
                    labels_file: str | None, labels: Labels | None) -> dict[str, Any]:
    """facts JSON 的 `flowchart`。未宣告依圖上順序；`required` 為真時 `--require-declared` 擋。"""
    nodes = labels["nodes"] if labels else {}
    route_labels = labels["routes"] if labels else {}
    return {
        "labels_file": labels_file,
        "required": labels_file is not None,
        "labels": {i: nodes[i] for i in ids if i in nodes},
        "undeclared": [i for i in ids if i not in nodes],
        "route_labels": {r: route_labels[r]["label"] for r in routes if r in route_labels},
        "undeclared_routes": [r for r in routes if r not in route_labels],
        "graph": structure,
    }
