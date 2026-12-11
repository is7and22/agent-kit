"""節點標籤檔：流程圖上每個節點顯示什麼名字。項目宣告，kit 不從程式推導。

設定檔寫 `node_labels = "<相對路徑>.toml"`，該檔每個圖節點一節：

```toml
[nodes."request:collect"]   # 圖節點 id（flow 內是 flow:node，TOML 鍵要加引號）
label = "收集欄位"            # 必填：流程圖上的名字
domain = "N1"                # 選填：屬於哪個設計節點，原樣進 facts JSON，流程圖前置這個代號
```

宣告了圖上沒有的 id 直接 raise：改了節點名而沒改標籤檔，圖上會默默少一個名字。
"""
from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

_FIELDS = frozenset({"label", "domain"})


def _text(value: object, where: str, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 必須是非空字串——空的宣告與沒有宣告在圖上長得一樣")
    return value.strip()


def parse_labels(data: Mapping[str, object], source: str) -> dict[str, dict[str, str | None]]:
    """解析後的標籤檔 → `{節點 id: {"label", "domain"}}`。形狀錯直接 raise，指出哪一節。"""
    unknown = sorted(set(data) - {"nodes"})
    if unknown:
        raise ValueError(f"{source} 有不認得的鍵 {unknown}；只認 [nodes.<節點 id>]")
    nodes = data.get("nodes", {})
    if not isinstance(nodes, Mapping):
        raise ValueError(f"{source} 的 nodes 必須是表格，每個節點一節 [nodes.<節點 id>]")
    out: dict[str, dict[str, str | None]] = {}
    for node_id, entry in nodes.items():
        where = f"{source} 的 [nodes.{node_id!r}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{where} 必須是表格")
        extra = sorted(set(entry) - _FIELDS)
        if extra:
            raise ValueError(f"{where} 有不認得的欄位 {extra}；合法欄位：{sorted(_FIELDS)}")
        out[node_id] = {"label": _text(entry.get("label"), f"{where} 的 label", required=True),
                        "domain": _text(entry.get("domain"), f"{where} 的 domain", required=False)}
    return out


def load_labels(path: Path, graph_ids: Iterable[str]) -> dict[str, dict[str, str | None]]:
    """讀標籤檔並對照圖上的節點 id。宣告了圖上沒有的 id 就 raise，訊息列出是哪幾個。"""
    with path.open("rb") as f:
        labels = parse_labels(tomllib.load(f), path.name)
    known = set(graph_ids)
    missing = sorted(set(labels) - known)
    if missing:
        raise ValueError(f"{path.name} 宣告了圖上沒有的節點 id：{missing}；圖上的節點 id：{sorted(known)}")
    return labels


def flowchart_facts(structure: dict[str, Any] | None, ids: list[str],
                    labels_file: str | None, labels: dict[str, dict[str, str | None]]) -> dict[str, Any]:
    """facts JSON 的 `flowchart`。`undeclared` 依圖上順序；`required` 為真時 `--require-declared` 擋。"""
    return {
        "labels_file": labels_file,
        "required": labels_file is not None,
        "labels": {i: labels[i] for i in ids if i in labels},
        "undeclared": [i for i in ids if i not in labels],
        "graph": structure,
    }
