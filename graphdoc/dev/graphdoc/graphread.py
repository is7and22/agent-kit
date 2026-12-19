"""讀圖：從已編譯的 LangGraph 取出節點、邊與節點上的宣告物件。只做 introspection，
不讀原始碼、不用語法樹。

節點 id 用 `get_graph(xray=1)` 的命名：flow 內部的節點是 `flow:node`。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langgraph.prebuilt import ToolNode

from dev.chat.declare import FlowGraphs
from dev.manifest.framework import is_middleware_node

#: kit 自己的節點（框架節點）住在這些子套件的模組裡。只列 kit 的子套件：項目若也用
#: `dev` 命名空間，不會因此被當成 kit 而躲過 `--require-declared`
_KIT_PREFIXES = ("dev.chat.", "dev.contracts.", "dev.eval.", "dev.graphdoc.", "dev.infra.")
#: `create_agent` 自己的節點（`model`）住在這裡；kit 的迴圈層用它組，算框架節點
_FRAMEWORK_PREFIXES = ("langchain.agents.",)
_DECL_ATTRS = ("__node_label__", "__node_reads__", "__node_writes__")


@dataclass(frozen=True)
class GraphNode:
    id: str
    flow: str | None
    fn: Any
    bound_tools: tuple[str, ...]
    retry_attempts: int | None

    @property
    def is_tool_node(self) -> bool:
        return bool(self.bound_tools)

    @property
    def is_kit(self) -> bool:
        """kit 或框架的節點。LangChain middleware 的節點（`<名字>.before_model` 這類）一律算框架，
        項目自己寫的 middleware 也一樣：節點是 create_agent 依 hook 產的，不是項目加的。"""
        if is_middleware_node(self.id):
            return True
        module = getattr(self.fn, "__module__", "") or ""  # 動態取值：任意可呼叫物件
        return module.startswith(_KIT_PREFIXES + _FRAMEWORK_PREFIXES)

    @property
    def local_id(self) -> str:
        return self.id.rpartition(":")[2]


@dataclass(frozen=True)
class GraphEdge:
    source: str
    target: str
    label: str | None
    conditional: bool


def compiled_graph(agent: Any) -> Any | None:
    """agent 的整張已編譯圖：`FlowGraphs` 取 `get_compiled_graph()`，本身就是已編譯圖
    （有 `get_graph`）就用它，都不是回 None。"""
    if isinstance(agent, FlowGraphs):
        return agent.get_compiled_graph()
    return agent if callable(getattr(agent, "get_graph", None)) else None  # 動態取值：能力檢查


def _has_decl(obj: Any) -> bool:
    return any(hasattr(obj, a) for a in _DECL_ATTRS)


def _callable_of(data: Any) -> Any:
    """帶宣告的那個物件。巢狀子圖（`add_node("x", compiled)`）的宣告掛在已編譯圖本身，
    一般節點掛在 `RunnableCallable` 包著的函式上。"""
    if _has_decl(data):
        return data
    fn = getattr(data, "afunc", None) or getattr(data, "func", None)  # 動態取值：RunnableCallable 才有
    if fn is None:
        return None
    inner = getattr(fn, "__wrapped__", None)  # 動態取值：functools.wraps 才有
    return inner if inner is not None and _has_decl(inner) and not _has_decl(fn) else fn


def _retry_map(compiled: Any, prefix: str = "", seen: set[int] | None = None) -> dict[str, int]:
    """`{節點 id: max_attempts}`，沿子圖往下走。retry 是圖上的宣告（`add_node(retry_policy=)`）。"""
    seen = set() if seen is None else seen
    if id(compiled) in seen:
        return {}
    seen.add(id(compiled))
    found: dict[str, int] = {}
    for name, node in (getattr(compiled, "nodes", None) or {}).items():  # 動態取值：LangGraph 內部結構
        policies = getattr(node, "retry_policy", None)  # 動態取值：LangGraph 內部結構
        if policies:
            found[prefix + name] = max(p.max_attempts for p in policies)
        bound = getattr(node, "bound", None)  # 動態取值：子圖掛在 bound 上
        if isinstance(getattr(bound, "nodes", None), dict):  # 動態取值：LangGraph 內部結構
            found.update(_retry_map(bound, f"{prefix}{name}:", seen))
    return found


def read_graph(compiled: Any, xray: int | bool = 1) -> tuple[list[GraphNode], list[GraphEdge]]:
    """文件用 `xray=1`，子圖只展開一層。要看到每一層的節點時給 `True`。"""
    graph = compiled.get_graph(xray=xray)
    retries = _retry_map(compiled)
    nodes: list[GraphNode] = []
    for node_id, node in graph.nodes.items():
        if node_id.rpartition(":")[2] in ("__start__", "__end__"):
            continue
        flow = node_id.split(":", 1)[0] if ":" in node_id else None
        data = node.data
        tools = tuple(sorted(data.tools_by_name)) if isinstance(data, ToolNode) else ()
        nodes.append(GraphNode(node_id, flow, _callable_of(data), tools, retries.get(node_id)))
    edges = [GraphEdge(e.source, e.target, e.data, e.conditional) for e in graph.edges]
    return nodes, edges


def node_runnables(compiled: Any, xray: int | bool = 1) -> dict[str, Any]:
    """`{節點 id: 圖上掛的 Runnable}`。`GraphNode.fn` 只有函式，巢狀子圖與工具節點要看原物件。"""
    return {i: n.data for i, n in compiled.get_graph(xray=xray).nodes.items()}


def bound_tool_objects(compiled: Any) -> dict[str, Any]:
    """圖上 `ToolNode` 綁的 tool 物件，`{名稱: tool}`。"""
    found: dict[str, Any] = {}
    for node in compiled.get_graph(xray=1).nodes.values():
        if isinstance(node.data, ToolNode):
            found.update(node.data.tools_by_name)
    return found


def raw_mermaid(compiled: Any) -> str:
    """原始 LangGraph 圖（xray=1）。"""
    return str(compiled.get_graph(xray=1).draw_mermaid())
