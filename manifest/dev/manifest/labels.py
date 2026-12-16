"""標籤檔：每個圖節點給人看的名字、分組，每個路由函式的判斷。項目宣告，kit 不從程式推導。

正式環境產生 manifest 要讀它，開發用的 graphdoc 也讀它，所以解析放在這裡，graphdoc 引用。

```toml
[groups.intake]              # 選填：分組 id 與顯示名稱。寫了這一節，節點的 group 就是這裡的 id
label = "受理"

[nodes."request:collect"]    # 圖節點 id（子圖內是 子圖:節點，TOML 鍵要加引號）
label = "收集欄位"            # 必填：給人看的名字
domain = "N1"                # 選填：屬於哪個設計節點
group = "intake"             # 選填：屬於哪一組。一個節點寫了，每個圖節點都要寫（graphdoc 擋）
parallel_group = "fanout-1"  # 選填：同時跑的那幾個節點寫同一個值
emits = ["user"]             # 選填：這個節點會產出給誰看的內文

[routes.route_after_collect] # 路由函式名（add_conditional_edges 的分支名，預設就是函式名）
label = "欄位齊了嗎"          # 必填：菱形裡寫要判斷什麼

[tools.read_ticket]          # 工具名（圖上工具節點裡的工具，或自寫節點用 report_tool_call 回報的名字）
label = "讀單子"              # 必填：領域層寫「做了什麼」
target = "path"              # 選填：對象參數名，領域層組成「讀單子：<path 的值>」
reported_by = ["fetch"]      # 選填：哪幾個自寫節點回報這個工具（圖節點 id）。不在工具節點裡的工具必填
```

工具節點（`ToolNode`）裡的工具從圖上讀得到；自寫節點呼叫的工具（`report_tool_call`，或節點裡直接
呼叫的 LangChain tool）從圖上讀不到，宣告時寫 `reported_by` 指出是哪幾個節點，節點 id 要在圖上。
同一個工具兩邊都用，仍只寫一節。

LangChain middleware 的節點（`<名字>.before_model` 這類）與 `create_agent` 的路由函式是框架的，
不必宣告：沒寫時 `build_manifest` 用 `dev.manifest.framework` 的預設。

沒寫 `[groups]` 的檔，節點的 `group` 同時是分組 id 與顯示名稱（graphdoc 既有的寫法）。
宣告了圖上沒有的節點 id 或路由函式直接 raise：改了名字而沒改標籤檔，圖上會默默少一個名字。
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

#: 標籤檔的三種節，各自認得的欄位
FIELDS = MappingProxyType(
    {
        "nodes": frozenset({"label", "domain", "group", "parallel_group", "emits"}),
        "routes": frozenset({"label"}),
        "groups": frozenset({"label"}),
        "tools": frozenset({"label", "target", "reported_by"}),
    }
)

NodeLabel = dict[str, Any]


@dataclass(frozen=True)
class LabelFile:
    """解析後的標籤檔。`nodes` 每項至少有 `label`、`domain`（沒寫為 None）；其餘欄位寫了才有鍵。"""

    nodes: dict[str, NodeLabel]
    routes: dict[str, dict[str, str]]
    groups: dict[str, dict[str, str]] = field(default_factory=dict)
    #: 工具名 → `{"label", "target"?, "reported_by"?}`
    tools: dict[str, dict[str, str]] = field(default_factory=dict)


def _text(value: object, where: str, required: bool) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 必須是非空字串——空的宣告與沒有宣告在圖上長得一樣")
    return value.strip()


def _texts(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{where} 必須是非空的字串清單")
    return [str(_text(v, where, required=True)) for v in value]


def _entry(key: str, name: str, entry: Mapping[str, object], where: str) -> dict[str, Any]:
    extra = sorted(set(entry) - FIELDS[key])
    if extra:
        raise ValueError(f"{where} 有不認得的欄位 {extra}；合法欄位：{sorted(FIELDS[key])}")
    out: dict[str, Any] = {"label": _text(entry.get("label"), f"{where} 的 label", required=True)}
    if key == "tools" and "target" in entry:
        out["target"] = _text(entry["target"], f"{where} 的 target", required=True)
    if key == "tools" and "reported_by" in entry:
        out["reported_by"] = _texts(entry["reported_by"], f"{where} 的 reported_by")
    if key != "nodes":
        return out
    out["domain"] = _text(entry.get("domain"), f"{where} 的 domain", required=False)
    # 下面幾個沒寫就不放鍵：不寫它們的檔，解析結果與加這些欄位之前相同
    for optional in ("group", "parallel_group"):
        if optional in entry:
            out[optional] = _text(entry[optional], f"{where} 的 {optional}", required=True)
    if "emits" in entry:
        out["emits"] = _texts(entry["emits"], f"{where} 的 emits")
    return out


def _section(data: Mapping[str, object], key: str, source: str) -> dict[str, dict[str, Any]]:
    table = data.get(key, {})
    if not isinstance(table, Mapping):
        raise ValueError(f"{source} 的 {key} 必須是表格，每一項一節 [{key}.<名稱>]")
    out: dict[str, dict[str, Any]] = {}
    for name, entry in table.items():
        where = f"{source} 的 [{key}.{name!r}]"
        if not isinstance(entry, Mapping):
            raise ValueError(f"{where} 必須是表格")
        out[name] = _entry(key, name, entry, where)
    return out


def parse_label_file(data: Mapping[str, object], source: str) -> LabelFile:
    """解析後的 TOML → `LabelFile`。形狀錯直接 raise，指出哪一節。"""
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        raise ValueError(
            f"{source} 有不認得的鍵 {unknown}；只認 [nodes.<節點 id>]、[routes.<路由函式名>]、[groups.<分組 id>] 與 [tools.<工具名>]"
        )
    labels = LabelFile(
        nodes=_section(data, "nodes", source),
        routes=_section(data, "routes", source),
        groups=_section(data, "groups", source),
        tools=_section(data, "tools", source),
    )
    if labels.groups:
        for node_id, entry in labels.nodes.items():
            group = entry.get("group")
            if group is not None and group not in labels.groups:
                raise ValueError(
                    f"{source} 的 [nodes.{node_id!r}] 的 group {group!r} 不在 [groups] 裡；"
                    f"寫了 [groups] 時 group 要寫分組 id：{sorted(labels.groups)}"
                )
    return labels


def read_label_file(path: Path) -> LabelFile:
    with path.open("rb") as f:
        return parse_label_file(tomllib.load(f), path.name)


def check_against_graph(
    labels: LabelFile,
    source: str,
    graph_ids: Iterable[str],
    routes: Iterable[str],
    tools: Iterable[str] | None = None,
) -> None:
    """宣告了圖上沒有的節點 id、路由函式或工具（有給 `tools` 時）就 raise，訊息列出是哪幾個。

    寫了 `reported_by` 的工具算圖上有（自寫節點回報的），但它列的節點 id 要在圖上。"""
    ids = set(graph_ids)
    stale = {t: sorted(set(e["reported_by"]) - ids) for t, e in labels.tools.items() if "reported_by" in e}
    stale = {t: missing for t, missing in stale.items() if missing}
    if stale:
        raise ValueError(f"{source} 的工具 reported_by 寫了圖上沒有的節點 id：{stale}；圖上的節點 id：{sorted(ids)}")
    checks: list[tuple[Mapping[str, Any], set[str], str]] = [
        (labels.nodes, ids, "節點 id"),
        (labels.routes, set(routes), "路由函式"),
    ]
    if tools is not None:
        checks.append((labels.tools, set(tools) | set(reported_tools(labels)), "工具"))
    for declared, known, what in checks:
        missing = sorted(set(declared) - known)
        if missing:
            raise ValueError(f"{source} 宣告了圖上沒有的{what}：{missing}；圖上的{what}：{sorted(known)}")


def reported_tools(labels: LabelFile) -> list[str]:
    """寫了 `reported_by` 的工具名（自寫節點回報的），依標籤檔順序。"""
    return [t for t, e in labels.tools.items() if "reported_by" in e]


__all__ = ["FIELDS", "LabelFile", "check_against_graph", "parse_label_file", "read_label_file", "reported_tools"]
