"""`dev.chat.introspection`：LangGraph 編譯後的圖 → `dev.contracts.graph` 的中立描述。

規則本身（`validate_node_contracts`）的測試在 contracts 子套件。這裡驗的是對話側的
adapter：`@node_io` 宣告讀得出來、節點角色分得對、邊的條件照實反映，最後把結果餵給
節點契約驗證跑一次。
"""
from __future__ import annotations

from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from dev.chat.introspection import graph_edges, graph_nodes
from dev.chat.state import ChatState
from dev.contracts.graph import NodeKind
from dev.contracts.node_contract import validate_node_contracts
from dev.contracts.node_io import node_io


@tool
def lookup_item(query: str) -> str:
    """示範用的伺服器側工具。"""
    return "[]"


@node_io(summary="讀取上一輪留下的欄位", label="讀欄位",
         reads=("form_slots",), writes={"intent": "str"})
async def read_slots(state: ChatState) -> dict:
    return {"intent": "demo"}


@node_io(summary="依意圖回覆", label="回覆", reads=("intent",), writes={"messages": ""})
async def reply(state: ChatState) -> dict:
    return {"messages": [AIMessage(content="ok")]}


@node_io(summary="讀一個沒有人寫的欄位", label="斷點", reads=("confidence",))
async def dangling(state: ChatState) -> dict:
    return {}


def _route(state: ChatState) -> str:
    return "has_intent" if state.get("intent") else "no_intent"


def _demo_graph(*, with_dangling: bool = False):
    builder = StateGraph(ChatState)
    builder.add_node("read_slots", read_slots)
    builder.add_node("tools", ToolNode([lookup_item]))
    builder.add_node("reply", reply)
    builder.add_edge(START, "read_slots")
    builder.add_conditional_edges("read_slots", _route, {"has_intent": "reply", "no_intent": "tools"})
    builder.add_edge("tools", "reply")
    if with_dangling:
        builder.add_node("dangling", dangling)
        builder.add_edge("reply", "dangling")
        builder.add_edge("dangling", END)
    else:
        builder.add_edge("reply", END)
    return builder.compile().get_graph(xray=1)


def _specs(graph):
    routing = {e.source for e in graph.edges if getattr(e, "data", None)}
    return graph_nodes(graph, interrupting=set(), routing=routing)


def test_node_io_declarations_are_read_back():
    by_id = {n.id: n for n in _specs(_demo_graph())}
    assert by_id["read_slots"].reads == frozenset({"form_slots"})
    assert by_id["read_slots"].writes == {"intent": "str"}
    assert by_id["read_slots"].label == "讀欄位"
    assert by_id["reply"].reads == frozenset({"intent"})


def test_node_kinds():
    by_id = {n.id: n for n in _specs(_demo_graph())}
    assert by_id["__start__"].kind == NodeKind.BOUNDARY
    assert by_id["read_slots"].kind == NodeKind.ROUTE
    assert by_id["tools"].kind == NodeKind.EXTERNAL
    assert by_id["tools"].semantic_tag == "tools:lookup_item"
    assert by_id["reply"].kind == NodeKind.COMPUTE


def test_interrupting_nodes_are_classified_first():
    graph = _demo_graph()
    by_id = {n.id: n for n in graph_nodes(graph, interrupting={"reply"}, routing=set())}
    assert by_id["reply"].kind == NodeKind.INTERRUPT


def test_conditional_edges_carry_their_condition():
    edges = {(e.source, e.target): e.condition for e in graph_edges(_demo_graph())}
    assert edges[("read_slots", "reply")] == "has_intent"
    assert edges[("read_slots", "tools")] == "no_intent"
    assert edges[("tools", "reply")] is None


def test_demo_flow_has_no_contract_issue():
    """`form_slots` 是跨回合帶過來的，在單次圖上看沒有上游，所以歸 persisted_keys。"""
    graph = _demo_graph()
    issues = validate_node_contracts(
        _specs(graph), graph_edges(graph),
        external_keys=frozenset({"messages"}),
        persisted_keys=frozenset({"form_slots"}),
    )
    assert not issues, "\n".join(str(i) for i in issues)


def test_dangling_read_is_reported():
    """反向：真的有斷點時要抓到，否則上一條可能是因為讀不出宣告而恆綠。"""
    graph = _demo_graph(with_dangling=True)
    issues = validate_node_contracts(
        _specs(graph), graph_edges(graph),
        external_keys=frozenset({"messages"}),
        persisted_keys=frozenset({"form_slots"}),
    )
    assert [(i.node_id, i.missing_key) for i in issues] == [("dangling", "confidence")]
