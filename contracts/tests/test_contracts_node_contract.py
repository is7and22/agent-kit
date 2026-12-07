"""`validate_node_contracts`：上游輸出是否滿足下游讀取。用最小圖驗規則本身。"""
from __future__ import annotations

from collections.abc import Iterable

from dev.contracts.graph import EdgeSpec, NodeKind, NodeSpec
from dev.contracts.node_contract import validate_node_contracts


def _node(
    nid: str,
    *,
    reads: Iterable[str] = (),
    writes: dict[str, str] | None = None,
    kind: NodeKind = NodeKind.COMPUTE,
) -> NodeSpec:
    return NodeSpec(id=nid, kind=kind, reads=frozenset(reads), writes=dict(writes or {}))


def test_detects_dangling_read() -> None:
    """有人讀但沒人寫，也不是外部輸入，要抓到。"""
    nodes = [_node("a", writes={"x": ""}), _node("b", reads=("x", "missing"))]
    edges = [EdgeSpec("a", "b")]
    issues = validate_node_contracts(nodes, edges)
    assert [i.missing_key for i in issues] == ["missing"]
    assert issues[0].node_id == "b", "指名的應該是讀不到東西的節點"


def test_upstream_is_transitive() -> None:
    """A → B → C：A 寫的東西 C 也讀得到，不能只看直接前驅。"""
    nodes = [_node("a", writes={"x": ""}), _node("b"), _node("c", reads=("x",))]
    edges = [EdgeSpec("a", "b"), EdgeSpec("b", "c")]
    assert validate_node_contracts(nodes, edges) == []


def test_downstream_writes_do_not_count() -> None:
    """只有上游算數，下游寫的東西上游讀不到。"""
    nodes = [_node("a", reads=("x",)), _node("b", writes={"x": ""})]
    edges = [EdgeSpec("a", "b")]
    assert [i.missing_key for i in validate_node_contracts(nodes, edges)] == ["x"]


def test_cycle_does_not_hang() -> None:
    """對話流程的重入會形成環，不是異常。"""
    nodes = [_node("a", reads=("x",), writes={"x": ""}), _node("b")]
    edges = [EdgeSpec("a", "b"), EdgeSpec("b", "a")]
    assert validate_node_contracts(nodes, edges) == []


def test_external_and_persisted_keys_are_accepted() -> None:
    nodes = [_node("entry", reads=("messages", "form_slots"))]
    assert validate_node_contracts(
        nodes, [],
        external_keys=frozenset({"messages"}),
        persisted_keys=frozenset({"form_slots"}),
    ) == []


def test_boundary_nodes_are_skipped() -> None:
    """`__start__` / `__end__` 沒有 I/O 是正常的。"""
    nodes = [_node("__start__", reads=("x",), kind=NodeKind.BOUNDARY)]
    assert validate_node_contracts(nodes, []) == []


def test_issue_message_names_node_and_key() -> None:
    nodes = [_node("b", reads=("missing",))]
    [issue] = validate_node_contracts(nodes, [])
    assert "`b`" in str(issue) and "`missing`" in str(issue)
