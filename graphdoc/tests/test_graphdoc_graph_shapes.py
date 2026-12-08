"""範例 agent 以外的圖形狀：kit 的 ReAct 子圖、巢狀子圖。不進 golden，只驗判定。"""
from __future__ import annotations

import dataclasses
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.contracts import Checkpoint
from dev.contracts.node_io import mark_node, node_io
from dev.graphdoc.check import generate, undeclared_errors
from dev.graphdoc.project import GraphDocProject
from graphdoc_sample.agent import lookup_item
from graphdoc_sample.project import make_project


class _FakeToolLlm(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _project(build: Any) -> GraphDocProject:
    return dataclasses.replace(make_project(), slug="shape", build_agent=build,
                               tools=lambda: [lookup_item], sections=())


def _react_agent() -> IntentRouter:
    llm = _FakeToolLlm(messages=iter([AIMessage(content="假")]))
    flow = build_react_subgraph(llm=llm, tools=[lookup_item], system_prompt="假")
    return IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=InMemorySaver())


def test_react_tool_node_counts_as_tool_calling_declaration() -> None:
    """矩陣裡 ToolNode 判「宣告，接線一致」時，工具呼叫不能同時出現在「沒有宣告的檢查點」。"""
    _, _, facts = generate(_project(_react_agent))
    tools_node = next(n for n in facts["nodes"] if n["id"] == "react:tools")
    assert tools_node["cells"][Checkpoint.TOOL_CALLING.value]["state"] == "宣告，接線一致"
    assert Checkpoint.TOOL_CALLING.value not in facts["undeclared"]["checkpoints"]
    assert not any("工具呼叫" in e for e in undeclared_errors(facts))


def _nested_agent(marked: bool) -> Any:
    @node_io(summary="內層", label="內層", writes={"messages": "list"})
    async def inner(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="假")]}

    sub = StateGraph(ChatState)
    sub.add_node("inner", inner)
    sub.add_edge(START, "inner")
    sub.add_edge("inner", END)
    compiled_sub = sub.compile()
    if marked:
        mark_node(compiled_sub, label="巢狀子圖")

    outer = StateGraph(ChatState)
    outer.add_node("sub", compiled_sub)
    outer.add_edge(START, "sub")
    outer.add_edge("sub", END)
    # xray=1 只展開一層：flow 裡再放一張已編譯圖，那張圖在節點表上是一個節點（flow:sub）
    return IntentRouter(flows={"f": outer.compile()}, default_flow="f", checkpointer=InMemorySaver())


def test_nested_subgraph_declared_by_mark_node() -> None:
    _, _, unmarked = generate(_project(lambda: _nested_agent(marked=False)))
    assert "f:sub" in unmarked["undeclared"]["nodes"]
    _, _, marked = generate(_project(lambda: _nested_agent(marked=True)))
    assert "f:sub" not in marked["undeclared"]["nodes"]
    assert next(n for n in marked["nodes"] if n["id"] == "f:sub")["label"] == "巢狀子圖"
