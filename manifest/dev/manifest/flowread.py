"""流程圖的結構：從 `StateGraph` 的 builder 逐層讀節點、邊與條件分支。

`get_graph(xray=1)` 把子圖攤平後，條件邊只剩「來源、目標、鍵」：分不出哪幾條屬於
同一個路由函式，子圖的入口與出口也被改接到子圖內的節點。流程圖要一個路由函式畫一個
菱形，所以改讀 builder：`builder.branches` 保留了路由函式與它的 path_map。

節點 id 與 graphdoc 的 `graphread` 相同（flow 內是 `flow:node`），展開深度也相同（只展開一層）。
manifest 要它、開發用的 graphdoc 也要它，所以放在這裡，graphdoc 引用。
排序只依 `add_node` 順序與 path_map 順序，不依 set 的迭代順序：golden file 要逐位元相同。
"""
from __future__ import annotations

from typing import Any

from langgraph.constants import END, START
from langgraph.graph import StateGraph

#: 只展開一層子圖，與 `get_graph(xray=1)` 一致
_MAX_DEPTH = 1

#: 節點函式上的宣告：「這個節點是 Routing 的開放出口」。`dev.chat.open_exit.build_react_open_exit`
#: 貼上，`open_exit_ids` 讀出，`build_manifest` 寫成 `metadata.open_exit`。由程式宣告，不從標籤檔讀：
#: 出口是建構函式造的，作者不必記得另外標
OPEN_EXIT_MARKER = "__open_exit__"


def _builder_of(runnable: Any) -> StateGraph | None:
    builder = getattr(runnable, "builder", None)  # 動態取值：已編譯圖才有 builder
    return builder if isinstance(builder, StateGraph) else None


def _route_labels(path: Any) -> dict[str, str]:
    """路由函式上 `@route_labels` 的宣告；沒有就空。"""
    fn = getattr(path, "func", None) or getattr(path, "afunc", None)  # 動態取值：RunnableCallable 才有
    for obj in (fn, getattr(fn, "__wrapped__", None)):  # 動態取值：functools.wraps 才有
        labels = getattr(obj, "__route_labels__", None)  # 動態取值：自家標記屬性
        if isinstance(labels, dict):
            return labels
    return {}


def _branch_label(key: object, target: str, declared: dict[str, str]) -> str | None:
    """分支線上的字：有 `@route_labels` 用宣告；鍵等於目標名時省略（同 LangGraph 的畫法）。"""
    if isinstance(key, str) and key in declared:
        return declared[key]
    return None if key == target else str(key)


def _level(builder: StateGraph, prefix: str, depth: int) -> dict[str, Any]:
    names = list(builder.nodes)
    position = {START: -1, **{n: i for i, n in enumerate(names)}, END: len(names)}

    def full(name: str) -> str:
        return prefix + name

    def rank(name: str) -> int:
        return position.get(name, len(names) + 1)

    nodes: list[dict[str, Any]] = []
    for name in names:
        sub = _builder_of(builder.nodes[name].runnable) if depth < _MAX_DEPTH else None
        entry: dict[str, Any] = {"id": full(name)}
        if sub is not None:
            entry["graph"] = _level(sub, f"{full(name)}:", depth + 1)
        nodes.append(entry)

    pairs: set[tuple[str, str, str | None]] = {(s, e, None) for s, e in builder.edges}
    pairs |= {(s, e, None) for starts, e in builder.waiting_edges for s in starts}
    for name in names:   # Command(goto=) 的去向：節點自己宣告 destinations，沒有路由函式
        destinations = builder.nodes[name].ends or ()
        if isinstance(destinations, dict):
            pairs |= {(name, target, label or None) for target, label in destinations.items()}
        else:
            pairs |= {(name, target, None) for target in destinations}
    edges = [{"source": full(s), "target": full(e), "label": label}
             for s, e, label in sorted(pairs, key=lambda p: (rank(p[0]), rank(p[1]), p[2] or ""))]

    branches: list[dict[str, Any]] = []
    for source in sorted(builder.branches, key=rank):
        for route, spec in builder.branches[source].items():
            declared = _route_labels(spec.path)
            path_map: dict[Any, str] = dict(spec.ends) if spec.ends is not None else {n: n for n in [*names, END]}
            branches.append({
                "source": full(source),
                "route": route,
                "targets": [{"target": full(target), "label": _branch_label(key, target, declared)}
                            for key, target in path_map.items()],
            })
    return {"start": full(START), "end": full(END), "nodes": nodes, "edges": edges, "branches": branches}


def flow_structure(compiled: Any) -> dict[str, Any] | None:
    """整張圖的流程結構；不是 `StateGraph` 編出來的圖（例：functional API）回 None。"""
    builder = _builder_of(compiled)
    return _level(builder, "", 0) if builder is not None else None


def _node_function(runnable: Any) -> Any:
    return getattr(runnable, "afunc", None) or getattr(runnable, "func", None)  # 動態取值：RunnableCallable 才有


def open_exit_ids(compiled: Any) -> list[str]:
    """帶 `OPEN_EXIT_MARKER` 的節點 id（寫法同 `node_ids`，子圖內是 `子圖:節點`），展開深度與 `flow_structure` 相同。"""

    def walk(builder: StateGraph, prefix: str, depth: int) -> list[str]:
        out: list[str] = []
        for name, spec in builder.nodes.items():
            if getattr(_node_function(spec.runnable), OPEN_EXIT_MARKER, False) is True:  # 動態取值：自家標記屬性
                out.append(prefix + name)
            sub = _builder_of(spec.runnable) if depth < _MAX_DEPTH else None
            if sub is not None:
                out += walk(sub, f"{prefix}{name}:", depth + 1)
        return out

    builder = _builder_of(compiled)
    return walk(builder, "", 0) if builder is not None else []


def node_ids(level: dict[str, Any]) -> list[str]:
    """結構裡每個可以宣告標籤的節點 id（含子圖本身），依出現順序。"""
    out: list[str] = []
    for node in level["nodes"]:
        out.append(node["id"])
        if "graph" in node:
            out += node_ids(node["graph"])
    return out


def route_names(level: dict[str, Any]) -> list[str]:
    """結構裡每個路由函式名（分支名），依出現順序、不重複：同一個函式接在兩處只宣告一次。"""
    out = [b["route"] for b in level["branches"]]
    for node in level["nodes"]:
        if "graph" in node:
            out += route_names(node["graph"])
    return list(dict.fromkeys(out))


def tool_names(compiled: Any) -> list[str]:
    """圖上工具節點（`ToolNode` 這類有 `tools_by_name` 的）裡的工具名，依出現順序、不重複，展開深度與 `flow_structure` 相同。"""

    def walk(builder: StateGraph, depth: int) -> list[str]:
        out: list[str] = []
        for spec in builder.nodes.values():
            tools = getattr(spec.runnable, "tools_by_name", None)  # 動態取值：ToolNode 才有
            if isinstance(tools, dict):
                out += [str(name) for name in tools]
            sub = _builder_of(spec.runnable) if depth < _MAX_DEPTH else None
            if sub is not None:
                out += walk(sub, depth + 1)
        return out

    builder = _builder_of(compiled)
    return list(dict.fromkeys(walk(builder, 0))) if builder is not None else []
