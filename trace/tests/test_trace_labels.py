"""標籤檔：格式同 graphdoc 的 node_labels。"""
from __future__ import annotations

import pytest
from trace_support import LABELS

from dev.trace.labels import load_labels, parse_labels


def test_loads_nodes_and_routes() -> None:
    labels = load_labels(LABELS)
    assert labels.nodes["intercept_turn"] == "N0 攔截檢查"
    assert labels.nodes["classify_intent"] == "判斷意圖"
    assert labels.nodes["ask:prep"] == "準備 問題"
    assert labels.routes["route_after_intercept"] == "要攔截嗎"


@pytest.mark.parametrize("data", [
    {"edges": {}},
    {"nodes": {"a": {}}},
    {"nodes": {"a": {"label": " "}}},
    {"nodes": {"a": {"label": "甲", "domain": ""}}},
    {"nodes": "a"},
])
def test_bad_shape_raises(data: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parse_labels(data, "fake.toml")
