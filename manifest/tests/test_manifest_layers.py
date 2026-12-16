"""manifest 3 版：技術層節點、工具的領域名稱、middleware 的結果文字，與領域層怎麼讀它們。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import jsonschema
import pytest
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from dev.chat.flow_builders import build_react_subgraph
from dev.chat.intent_router import IntentRouter
from dev.manifest import (
    EFFECT_LABELS,
    ROUTE_LABELS,
    TECHNICAL,
    build_manifest,
    compute_version,
    domain_lines,
    load_schema,
    validate_manifest,
)
from dev.manifest.labels import read_label_file


@tool
def fake_search(keyword: str) -> str:
    """假的查詢。"""
    return "假"


class _Llm(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _agent(*middleware: Any) -> IntentRouter:
    flow = build_react_subgraph(llm=_Llm(messages=iter([AIMessage(content="假")])), tools=[fake_search],
                                system_prompt="假", middleware=list(middleware))
    return IntentRouter(flows={"react": flow}, default_flow="react", checkpointer=InMemorySaver())


LABELS = """\
[nodes.intercept_turn]
label = "攔截"
[nodes.intercept_reply]
label = "攔截回覆"
[nodes.classify_intent]
label = "判斷意圖"
[nodes.confirm_client_tool_calls]
label = "確認工具呼叫"
[nodes.react]
label = "查資料"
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

[tools.fake_search]
label = "查關鍵字"
target = "keyword"
"""


def _labels(tmp_path: Path, text: str = LABELS) -> Path:
    path = tmp_path / "node_labels.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_middleware_nodes_are_technical_and_need_no_label(tmp_path: Path) -> None:
    manifest = build_manifest(_agent(ModelCallLimitMiddleware(run_limit=2)), labels=_labels(tmp_path),
                              id="demo", name="示範")
    nodes = {n.id: n.metadata for n in manifest.nodes}
    limit = nodes["react/ModelCallLimitMiddleware.before_model"]
    assert limit.layer == TECHNICAL and limit.label == "ModelCallLimitMiddleware.before_model"   # 技術層顯示原名
    assert nodes["react/kit_loop.after_agent"].layer == TECHNICAL
    assert nodes["react/model"].layer is None and nodes["react/model"].label == "想下一步"
    assert [(t.name, t.label, t.target) for t in manifest.tools or ()] == [("fake_search", "查關鍵字", "keyword")]
    assert {e.id: e.label for e in manifest.effects or ()} == EFFECT_LABELS
    assert {e.data.label for e in manifest.edges if e.data} >= {ROUTE_LABELS["model_to_tools"]}
    jsonschema.validate(manifest.to_json(), load_schema())


def test_label_file_refuses_a_tool_not_on_the_graph(tmp_path: Path) -> None:
    text = LABELS + '\n[tools.not_there]\nlabel = "不存在"\n'
    with pytest.raises(ValueError, match="not_there"):
        build_manifest(_agent(), labels=_labels(tmp_path, text), id="demo", name="示範")


def test_label_file_tool_entry_shape(tmp_path: Path) -> None:
    labels = read_label_file(_labels(tmp_path))
    assert labels.tools == {"fake_search": {"label": "查關鍵字", "target": "keyword"}}
    with pytest.raises(ValueError, match="tools"):
        read_label_file(_labels(tmp_path, '[tools.fake_search]\nlabel = "x"\nextra = 1\n'))


def test_tool_on_tool_node_and_reported_by_custom_node_is_one_row(tmp_path: Path) -> None:
    """同一個工具 ToolNode 與自寫節點都用：一節宣告、manifest 一列。會紅：產生兩列或 reported_by 漏進 manifest。"""
    text = LABELS.replace('target = "keyword"\n', 'target = "keyword"\nreported_by = ["react:model"]\n')
    manifest = build_manifest(_agent(), labels=_labels(tmp_path, text), id="demo", name="示範")
    assert [(t.name, t.label, t.target) for t in manifest.tools or ()] == [("fake_search", "查關鍵字", "keyword")]
    assert manifest.to_json()["tools"] == [{"name": "fake_search", "label": "查關鍵字", "target": "keyword"}]


def test_reported_tool_is_declared_without_a_tool_node(tmp_path: Path) -> None:
    """不在工具節點裡的工具寫了 reported_by 就收；節點 id 不在圖上就 raise。會紅：照舊擋掉或不查節點 id。"""
    text = LABELS + '\n[tools.read_remote]\nlabel = "讀遠端"\ntarget = "ref"\nreported_by = ["react:model"]\n'
    manifest = build_manifest(_agent(), labels=_labels(tmp_path, text), id="demo", name="示範")
    assert [(t.name, t.target) for t in manifest.tools or ()] == [("fake_search", "keyword"), ("read_remote", "ref")]
    assert domain_lines(manifest, [{"node": "react/model", "tool_calls": [{"name": "read_remote", "target": "R-1"}]}]) \
        == ["讀遠端：R-1"]

    stale = LABELS + '\n[tools.read_remote]\nlabel = "讀遠端"\nreported_by = ["react:gone"]\n'
    with pytest.raises(ValueError, match="react:gone"):
        build_manifest(_agent(), labels=_labels(tmp_path, stale), id="demo", name="示範")
    with pytest.raises(ValueError, match="reported_by"):
        read_label_file(_labels(tmp_path, '[tools.x]\nlabel = "x"\nreported_by = []\n'))


def _hand_made(schema_version: int, **top: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"id": "demo", "name": "示範", "schemaVersion": schema_version,
                            "nodes": [{"id": "a", "metadata": {"label": "甲"}}], **top}
    return {**data, "version": compute_version(data)}


@pytest.mark.parametrize("top", [
    {"tools": [{"name": "t", "label": "查"}]},
    {"effects": [{"id": "limit_reached", "label": "到上限"}]},
])
def test_version_2_cannot_carry_layer_fields(top: dict[str, Any]) -> None:
    assert validate_manifest(_hand_made(3, **top)).schema_version == 3
    jsonschema.validate(_hand_made(3, **top), load_schema())
    with pytest.raises(ValidationError):
        validate_manifest(_hand_made(2, **top))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(_hand_made(2, **top), load_schema())


def test_version_2_node_cannot_be_technical() -> None:
    data: dict[str, Any] = {"id": "demo", "name": "示範", "schemaVersion": 2,
                            "nodes": [{"id": "a", "metadata": {"label": "甲", "layer": "technical"}}]}
    doc = {**data, "version": compute_version(data)}
    with pytest.raises(ValidationError, match="layer"):
        validate_manifest(doc)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(doc, load_schema())


def test_domain_lines_follow_the_layer_rules(tmp_path: Path) -> None:
    manifest = build_manifest(_agent(ModelCallLimitMiddleware(run_limit=2)), labels=_labels(tmp_path),
                              id="demo", name="示範")
    steps = [
        {"node": "react/model"},
        {"node": "react/kit_loop.after_model"},                         # 技術層：不出現
        {"node": "react/tools", "tool_calls": [{"name": "fake_search", "target": "甲"}]},
        {"node": "react/ModelCallLimitMiddleware.before_model"},        # 沒起作用：不出現
        {"node": "react/model"},
        {"node": "react/ModelCallLimitMiddleware.before_model", "effect": "limit_reached"},
        {"node": "react/unknown"},                                      # manifest 沒有：不出現
    ]
    assert domain_lines(manifest, steps) == [
        "想下一步", "查關鍵字：甲", "想下一步", "查到上限，用手上的資料回答",
    ]
