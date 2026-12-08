"""GraphIntrospectable 只有一份定義；IntentRouter 同時滿足它與 FlowGraphs。"""
from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver

import dev.chat.declare as declare
import dev.contracts.graph as contracts_graph
from dev.chat.flow_builders import build_static_reply_subgraph
from dev.chat.intent_router import IntentRouter


def _router() -> IntentRouter:
    return IntentRouter(flows={"chat": build_static_reply_subgraph("假回覆", label="閒聊")},
                        default_flow="chat", checkpointer=InMemorySaver())


def test_single_definition() -> None:
    assert declare.GraphIntrospectable is contracts_graph.GraphIntrospectable


def test_intent_router_satisfies_both() -> None:
    router = _router()
    assert isinstance(router, contracts_graph.GraphIntrospectable)
    assert isinstance(router, declare.FlowGraphs)


def test_old_three_members_alone_no_longer_match() -> None:
    """v0.5.0 語意變更：只實作 flow_names／get_flow_graph／get_compiled_graph 的類別不再算。"""

    class OldStyle:
        flow_names = ("a",)

        def get_flow_graph(self, name: str) -> object:
            return object()

        def get_compiled_graph(self) -> object:
            return object()

    assert not isinstance(OldStyle(), declare.GraphIntrospectable)
    assert isinstance(OldStyle(), declare.FlowGraphs)


def test_graph_nodes_include_flow_nodes() -> None:
    ids = {n.id for n in _router().graph_nodes()}
    assert "chat:reply" in ids
    assert "classify_intent" in ids
