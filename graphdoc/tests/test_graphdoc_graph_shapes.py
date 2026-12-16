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


def _labeled(tmp_path: Any, build: Any, labels: str) -> GraphDocProject:
    (tmp_path / "graphdoc.toml").write_text('title = "假"\nnode_labels = "node_labels.toml"\n', encoding="utf-8")
    (tmp_path / "node_labels.toml").write_text(labels, encoding="utf-8")
    return GraphDocProject(slug="shape", config_path=tmp_path / "graphdoc.toml", build_agent=build)


def _not_checkpoints(errors: list[str]) -> list[str]:
    """設定檔沒列檢查點，檢查點那幾條跟本測試無關。"""
    return [e for e in errors if not e.startswith("檢查點未宣告")]


def _limited_react_agent() -> IntentRouter:
    from langchain.agents.middleware import ModelCallLimitMiddleware

    llm = _FakeToolLlm(messages=iter([AIMessage(content="假")]))
    flow = build_react_subgraph(llm=llm, tools=[lookup_item], system_prompt="假",
                                middleware=[ModelCallLimitMiddleware(run_limit=2)])
    return IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=InMemorySaver())


_PROJECT_NODES = """\
[nodes.intercept_turn]
label = "攔截"
[nodes.intercept_reply]
label = "攔截回覆"
[nodes.classify_intent]
label = "判斷意圖"
[nodes.confirm_client_tool_calls]
label = "確認工具呼叫"
[nodes.react]
label = "查資料流程"
[nodes."react:model"]
label = "想下一步"
[nodes."react:tools"]
label = "查"
[routes.route_after_intercept]
label = "攔截了嗎？"
[routes.route]
label = "走哪個流程？"
[routes.route_after_flow]
label = "流程結束後？"
"""


def test_require_declared_wants_tool_domain_names_but_not_middleware_nodes(tmp_path: Any) -> None:
    """驗收 4：項目的工具沒寫領域名稱 → 紅；middleware 的節點與 create_agent 的路由不必宣告。"""
    _, _, facts = generate(_labeled(tmp_path, _limited_react_agent, _PROJECT_NODES))
    errors = _not_checkpoints(undeclared_errors(facts))
    assert errors == ["工具的領域名稱未宣告（node_labels.toml 沒有 [tools.lookup_item]）：lookup_item"]
    ids = [n["id"] for n in facts["nodes"]]
    assert "react:ModelCallLimitMiddleware.before_model" in ids, "測試要有 middleware 節點才驗得到"

    tools = '[tools.lookup_item]\nlabel = "查品項"\ntarget = "item_id"\n'
    _, _, facts = generate(_labeled(tmp_path, _limited_react_agent, _PROJECT_NODES + tools))
    assert _not_checkpoints(undeclared_errors(facts)) == []
    assert facts["flowchart"]["tool_labels"] == {"lookup_item": "查品項"}


def test_require_declared_accepts_a_reported_tool_and_does_not_ask_for_undeclared_reports(tmp_path: Any) -> None:
    """自寫節點回報的工具寫 `reported_by` 宣告：不算「圖上沒有」；沒宣告的回報從圖上讀不到，不擋。

    會紅：宣告了自寫節點的工具就 raise，或 `--require-declared` 要求回報的工具一定宣告。"""
    tools = (
        '[tools.lookup_item]\nlabel = "查品項"\n'
        '[tools.read_remote]\nlabel = "讀遠端"\ntarget = "ref"\nreported_by = ["react:model"]\n'
    )
    _, _, facts = generate(_labeled(tmp_path, _limited_react_agent, _PROJECT_NODES + tools))
    assert _not_checkpoints(undeclared_errors(facts)) == []
