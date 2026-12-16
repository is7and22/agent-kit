"""讀 graphdoc 的節點標籤檔（`node_labels` 那份 TOML）。只讀格式，不 import graphdoc：
那會把 langgraph 一起帶進來，而本工具只查一支 HTTP API。

```toml
[nodes."request:collect"]   # 圖節點 id（flow 內是 flow:node）
label = "收集欄位"
domain = "N1"                # 選填，顯示時前置

[routes.route_after_collect]
label = "欄位齊了嗎"

[tools.read_ticket]          # 工具在領域層的名字；摘要的工具呼叫帶它
label = "讀單子"
target = "path"
```

`[groups]` 是 manifest 用的，這裡收下不用。圖上有沒有這些 id 由 graphdoc `--check` 管；這裡只認形狀，不比對。
"""
from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class NodeLabels:
    nodes: Mapping[str, str] = field(default_factory=dict)
    routes: Mapping[str, str] = field(default_factory=dict)
    #: 工具名 → 領域層的名字（標籤檔 `[tools]`）
    tools: Mapping[str, str] = field(default_factory=dict)


def _display(entry: Mapping[str, object], where: str, with_domain: bool) -> str:
    label = entry.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError(f"{where} 的 label 必須是非空字串")
    # 標籤可以換行（流程圖用），摘要一行一個節點
    text = " ".join(label.split())
    domain = entry.get("domain") if with_domain else None
    if domain is not None and (not isinstance(domain, str) or not domain.strip()):
        raise ValueError(f"{where} 的 domain 必須是非空字串")
    return f"{domain.strip()} {text}" if isinstance(domain, str) else text


def parse_labels(data: Mapping[str, object], source: str) -> NodeLabels:
    unknown = sorted(set(data) - {"nodes", "routes", "tools", "groups"})
    if unknown:
        raise ValueError(
            f"{source} 有不認得的鍵 {unknown}；只認 [nodes.<節點 id>]、[routes.<路由函式名>]、[tools.<工具名>] 與 [groups.<分組 id>]"
        )
    out: dict[str, dict[str, str]] = {"nodes": {}, "routes": {}, "tools": {}}
    for key in ("nodes", "routes", "tools"):
        table = data.get(key, {})
        if not isinstance(table, Mapping):
            raise ValueError(f"{source} 的 {key} 必須是表格")
        for name, entry in table.items():
            where = f"{source} 的 [{key}.{name!r}]"
            if not isinstance(entry, Mapping):
                raise ValueError(f"{where} 必須是表格")
            out[key][name] = _display(entry, where, with_domain=key == "nodes")
    return NodeLabels(nodes=out["nodes"], routes=out["routes"], tools=out["tools"])


def load_labels(path: Path) -> NodeLabels:
    with path.open("rb") as f:
        return parse_labels(tomllib.load(f), path.name)
