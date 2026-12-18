"""讀圖：建構器組出的圖 → `dev.contracts` 的中立描述，以及給 `dev-graphdoc` 的節點標籤檔。

- `describe(compiled)` 回 `DocflowGraph`（滿足 `GraphIntrospectable`）：每個節點的
  `semantic_tag` 是 `docflow.<部分>`，`kind` 用固定的 `NodeKind`
- `labels_toml(compiled)` 產 graphdoc 的節點標籤檔：`label` 是節點的中文名，`domain` 是部分標籤，
  流程圖上每個節點都寫成「docflow.combine 合併」這種形狀。外層圖用 `xray=1` 展開內層圖，
  `run:summarize` 這類節點一樣有標籤

標籤檔由程式產生，不手寫：圖改了而標籤檔沒重產，graphdoc `--check` 會紅。
"""
from __future__ import annotations

from typing import Any

from langgraph.graph.state import CompiledStateGraph

from dev.contracts.graph import EdgeSpec, NodeKind, NodeSpec
from dev.docflow.graph import FRAMEWORK_TAGS, node_tag
from dev.docflow.parts import Part

#: 會呼叫模型的部分
LLM_PARTS = frozenset({Part.SUMMARIZE.tag, Part.COMBINE.tag, Part.EXTRACT.tag, Part.JUDGE.tag, Part.REVISE.tag})
_BOUNDARY = ("__start__", "__end__")


def _fn(data: Any) -> Any:
    return getattr(data, "afunc", None) or getattr(data, "func", None) or data  # 動態取值：RunnableCallable 的實際函式


def _tag(node_id: str, data: Any) -> str | None:
    local = node_id.rpartition(":")[2]
    return node_tag(_fn(data)) or FRAMEWORK_TAGS.get(local)


class DocflowGraph:
    """一張 docflow 圖的中立描述。"""

    def __init__(self, compiled: CompiledStateGraph, *, xray: bool = False) -> None:
        self._graph = compiled.get_graph(xray=1) if xray else compiled.get_graph()
        self._routing = {e.source for e in self._graph.edges if e.conditional}

    def graph_nodes(self) -> list[NodeSpec]:
        specs = []
        for node_id, node in self._graph.nodes.items():
            if node_id.rpartition(":")[2] in _BOUNDARY:
                specs.append(NodeSpec(id=node_id, kind=NodeKind.BOUNDARY))
                continue
            fn = _fn(node.data)
            tag = _tag(node_id, node.data)
            if tag in LLM_PARTS:
                kind = NodeKind.LLM
            elif tag == FRAMEWORK_TAGS["run"]:
                kind = NodeKind.SUBGRAPH
            elif node_id in self._routing:
                kind = NodeKind.ROUTE
            else:
                kind = NodeKind.COMPUTE
            specs.append(NodeSpec(
                id=node_id, kind=kind,
                reads=frozenset(getattr(fn, "__node_reads__", ())),  # 動態取值：node_io 的標記屬性
                writes=dict(getattr(fn, "__node_writes__", {})),  # 動態取值：同上
                semantic_tag=tag,
                summary=getattr(fn, "__node_summary__", None),  # 動態取值：同上
                label=getattr(fn, "__node_label__", None),  # 動態取值：同上
            ))
        return specs

    def graph_edges(self) -> list[EdgeSpec]:
        return [EdgeSpec(source=e.source, target=e.target, condition=str(e.data) if e.data else None) for e in self._graph.edges]

    def flow_names(self) -> list[str]:
        return []


def describe(compiled: CompiledStateGraph, *, xray: bool = False) -> DocflowGraph:
    return DocflowGraph(compiled, xray=xray)


#: 路由函式的判斷文字（菱形裡寫的）
ROUTE_QUESTIONS = {
    "route_after_redact": "遮蔽成功了嗎",
    "fan_out": "有幾組",
    "route_after_aggregate": "判定是什麼",
    "fan_out_cases": "有幾筆案例",
    "route_after_gate": "關卡過了嗎",
    "route_after_finalize": "處理後過關卡了嗎",
}
_FRAMEWORK_LABELS = {"output": "產出", "fail": "標失敗", "dataset": "讀資料集", "run": "跑內層圖",
                     "report": "彙整報告"}


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def labels_toml(compiled: CompiledStateGraph) -> str:
    """graphdoc 的節點標籤檔（`node_labels`）內容。節點依圖上順序，路由依函式名排序。"""
    graph = compiled.get_graph(xray=1)
    lines = ["# 由 dev.docflow.introspect.labels_toml 產生，不手改", ""]
    for node_id, node in graph.nodes.items():
        if node_id.rpartition(":")[2] in _BOUNDARY:
            continue
        fn = _fn(node.data)
        tag = _tag(node_id, node.data)
        label = getattr(fn, "__node_label__", None) or _FRAMEWORK_LABELS.get(node_id.rpartition(":")[2], node_id)  # 動態取值：node_io 的標記屬性
        lines += [f"[nodes.{_q(node_id)}]", f"label = {_q(label)}"]
        if tag:
            lines.append(f"domain = {_q(tag)}")
        lines.append("")
    # xray 展開後子圖本身不在節點表裡，graphdoc 的流程圖卻把它畫成一個框：另外補
    for name, spec in (getattr(getattr(compiled, "builder", None), "nodes", None) or {}).items():  # 動態取值：已編譯圖留著建構它的 StateGraph
        if hasattr(spec.runnable, "builder"):
            lines += [f"[nodes.{_q(name)}]", f"label = {_q(_FRAMEWORK_LABELS.get(name, name))}"]
            if name in FRAMEWORK_TAGS:
                lines.append(f"domain = {_q(FRAMEWORK_TAGS[name])}")
            lines.append("")
    for name in sorted(_route_names(compiled)):
        lines += [f"[routes.{name}]", f"label = {_q(ROUTE_QUESTIONS.get(name, name))}", ""]
    return "\n".join(lines).rstrip() + "\n"


def _route_names(compiled: Any, seen: set[int] | None = None) -> set[str]:
    """圖與子圖上所有分支（`add_conditional_edges`）的路由函式名。"""
    seen = set() if seen is None else seen
    if id(compiled) in seen:
        return set()
    seen.add(id(compiled))
    names: set[str] = set()
    builder = getattr(compiled, "builder", None)  # 動態取值：已編譯圖留著建構它的 StateGraph
    for branches in (getattr(builder, "branches", None) or {}).values():  # 動態取值：同上
        names.update(branches)
    for node in (getattr(builder, "nodes", None) or {}).values():  # 動態取值：同上
        runnable = getattr(node, "runnable", None)  # 動態取值：StateNodeSpec
        if hasattr(runnable, "builder"):
            names |= _route_names(runnable, seen)
    return names
