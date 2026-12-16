"""從已編譯的 LangGraph 圖＋標籤檔＋ agent 自己給的欄位產生 manifest，產完一律過驗證。

    manifest = build_manifest(
        agent,                                  # 已編譯圖，或有 get_compiled_graph() 的 agent（IntentRouter）
        labels=Path("node_labels.toml"),
        id="assistant", name="助手",
        examples=["怎麼查一筆資料？"],
        outcomes=[{"id": "answered", "label": "已回答"}],
    )

## 對照

| manifest | 來源 |
|---|---|
| `nodes[].id` | 圖節點 id，子圖內 `子圖:節點` 換成 `子圖/節點`（與 `stepName`、紀錄的節點名相同） |
| `nodes[].metadata` | 標籤檔 `[nodes.<圖節點 id>]` |
| `edges`（一般） | builder 的邊與 `Command(goto=)` 的去向，`conditional: false` |
| `edges`（條件） | builder 的條件分支，每個去向一條，`conditional: true`，`data.label` 是標籤檔 `[routes.<路由函式>]` |
| `groups` | 標籤檔 `[groups]`；沒寫時取節點 `group` 的值，id 與名稱相同 |
| `nodes[].metadata.open_exit` | 節點函式上的開放出口宣告（`build_react_open_exit` 貼的），不從標籤檔讀 |
| `nodes[].metadata.layer` | LangChain middleware 的節點一律 `"technical"`（`dev.manifest.framework`） |
| `tools` | 標籤檔 `[tools.<工具名>]`，收圖上工具節點裡有的工具，與寫了 `reported_by` 的自寫節點工具；同名只一列 |
| `effects` | 圖上有 middleware 節點時，kit 內建的結果文字（`dev.manifest.framework.EFFECT_LABELS`） |

正式環境要的是完整的名字：圖上有節點或路由函式沒在標籤檔宣告就 raise，列出是哪幾個。框架的節點與
路由（middleware 節點、create_agent 的路由函式）不必宣告，沒寫時用 `dev.manifest.framework` 的預設。
工具沒宣告領域名稱不擋（領域層顯示工具名）；要擋用 graphdoc 的 `--require-declared`。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from dev.manifest.flowread import flow_structure, node_ids, open_exit_ids, route_names, tool_names
from dev.manifest.framework import EFFECT_LABELS, ROUTE_LABELS, is_middleware_node
from dev.manifest.labels import LabelFile, check_against_graph, read_label_file, reported_tools
from dev.manifest.model import SEP, TECHNICAL, Manifest, make_manifest


def node_id(graph_node_id: str) -> str:
    """圖節點 id（`子圖:節點`）→ manifest 節點 id（`子圖/節點`）。LangGraph 的節點名不得含冒號，換了不會撞。"""
    return graph_node_id.replace(":", SEP)


def _compiled(agent: Any) -> Any:
    getter = getattr(agent, "get_compiled_graph", None)  # 動態取值：IntentRouter 這類 agent 才有
    return getter() if callable(getter) else agent


def _metadata(entry: Mapping[str, Any], groups: Mapping[str, str]) -> dict[str, Any]:
    meta: dict[str, Any] = {"label": entry["label"]}
    for key in ("domain", "parallel_group", "emits"):
        if entry.get(key) is not None:
            meta[key] = entry[key]
    if entry.get("group") is not None:
        meta["group"] = groups[str(entry["group"])]
    return meta


def _group_ids(labels: LabelFile) -> tuple[list[dict[str, str]], dict[str, str]]:
    """頂層 groups 與「節點寫的 group 值 → 分組 id」。"""
    if labels.groups:
        return (
            [{"id": gid, "label": entry["label"]} for gid, entry in labels.groups.items()],
            {gid: gid for gid in labels.groups},
        )
    names = list(dict.fromkeys(str(e["group"]) for e in labels.nodes.values() if e.get("group")))
    return [{"id": n, "label": n} for n in names], {n: n for n in names}


def _edges(level: dict[str, Any], route_labels: Mapping[str, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for edge in level["edges"]:
        entry: dict[str, Any] = {"source": node_id(edge["source"]), "target": node_id(edge["target"]), "conditional": False}
        if edge["label"]:
            entry["data"] = {"label": edge["label"]}
        out.append(entry)
    for branch in level["branches"]:
        for target in branch["targets"]:
            out.append(
                {
                    "source": node_id(branch["source"]),
                    "target": node_id(target["target"]),
                    "conditional": True,
                    "data": {"label": route_labels[branch["route"]]},
                }
            )
    for node in level["nodes"]:
        if "graph" in node:
            out += _edges(node["graph"], route_labels)
    return out


def build_manifest(
    agent: Any,
    *,
    labels: Path | LabelFile,
    id: str,  # noqa: A002 — 線材格式的欄位名
    name: str,
    examples: Sequence[str] = (),
    outcomes: Iterable[Mapping[str, str]] | None = None,
) -> Manifest:
    """產生並驗證 manifest。見模組 docstring。`labels` 給路徑就讀檔，給 `LabelFile` 就直接用。"""
    compiled = _compiled(agent)
    structure = flow_structure(compiled)
    if structure is None:
        raise ValueError("圖不是 StateGraph 編出來的，讀不到節點與路由函式；請自己組 manifest 並用 make_manifest 驗證")
    source = labels.name if isinstance(labels, Path) else "標籤檔"
    label_file = read_label_file(labels) if isinstance(labels, Path) else labels
    graph_ids, routes, tools = node_ids(structure), route_names(structure), tool_names(compiled)
    check_against_graph(label_file, source, graph_ids, routes, tools)

    framework = {i for i in graph_ids if is_middleware_node(i)}
    missing_nodes = [i for i in graph_ids if i not in label_file.nodes and i not in framework]
    missing_routes = [r for r in routes if r not in label_file.routes and r not in ROUTE_LABELS]
    if missing_nodes or missing_routes:
        raise ValueError(
            f"{source} 沒有宣告這些節點：{missing_nodes}；沒有宣告這些路由函式：{missing_routes}。"
            "manifest 是給畫面看的，每個節點要有名字、每個菱形要有判斷"
        )

    groups, group_of = _group_ids(label_file)
    exits = set(open_exit_ids(compiled))
    route_labels = {**ROUTE_LABELS, **{r: e["label"] for r, e in label_file.routes.items()}}

    def metadata(graph_id: str) -> dict[str, Any]:
        entry = label_file.nodes.get(graph_id) or {"label": graph_id.rsplit(":", 1)[-1]}
        meta = _metadata(entry, group_of)
        if graph_id in exits:
            meta["open_exit"] = True
        if graph_id in framework:
            meta["layer"] = TECHNICAL
        return meta

    data: dict[str, Any] = {
        "id": id,
        "name": name,
        "groups": groups,
        "nodes": [{"id": node_id(i), "metadata": metadata(i)} for i in graph_ids],
        "edges": _edges(structure, route_labels),
        "examples": list(examples),
    }
    if outcomes is not None:
        data["outcomes"] = [dict(o) for o in outcomes]
    # 工具節點的工具在前、自寫節點回報的在後，同名只一列；reported_by 只用來對照圖，不進 manifest
    names = list(dict.fromkeys([*tools, *reported_tools(label_file)]))
    declared_tools = [
        {"name": t, **{k: v for k, v in label_file.tools[t].items() if k != "reported_by"}}
        for t in names if t in label_file.tools
    ]
    if declared_tools:
        data["tools"] = declared_tools
    if framework:
        data["effects"] = [{"id": k, "label": v} for k, v in EFFECT_LABELS.items()]
    return make_manifest(data)


__all__ = ["build_manifest", "node_id"]
