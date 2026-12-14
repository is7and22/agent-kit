"""`@flywheel_signal` 的宣告與「宣告了卻沒送出」的驗證。"""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.graph import END, START, StateGraph

from dev.chat.declare import (
    assert_flywheel_signals,
    check_flywheel_signals,
    emit_flywheel_signal,
    flywheel_signal,
)
from dev.chat.declare.flywheel_signal import collect_pending_signals
from dev.chat.state import ChatState


@flywheel_signal("empty_result")
async def _emits(state: ChatState) -> dict[str, Any]:
    if not state.get("messages"):
        emit_flywheel_signal("empty_result", note="沒有訊息")
    return {}


@flywheel_signal("empty_result", "low_score")
async def _forgets_one(state: ChatState) -> dict[str, Any]:
    emit_flywheel_signal("empty_result")
    return {}


@flywheel_signal("empty_result")
async def _never_emits(state: ChatState) -> dict[str, Any]:
    return {}


@flywheel_signal("empty_result")
async def _emits_undeclared(state: ChatState) -> dict[str, Any]:
    emit_flywheel_signal("empty_result")
    emit_flywheel_signal("surprise")
    return {}


SUBTYPE = "empty_result"


@flywheel_signal("empty_result")
async def _non_literal(state: ChatState) -> dict[str, Any]:
    emit_flywheel_signal(SUBTYPE)
    return {}


def _graph(fn: Any) -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("node", fn)
    builder.add_edge(START, "node")
    builder.add_edge("node", END)
    return builder.compile()


def test_declared_and_emitted_is_green() -> None:
    assert check_flywheel_signals(_graph(_emits)) == []
    assert_flywheel_signals(_graph(_emits))


@pytest.mark.parametrize(
    ("fn", "needle"),
    [
        (_never_emits, "宣告了 'empty_result'"),
        (_forgets_one, "宣告了 'low_score'"),
        (_emits_undeclared, "未宣告的 'surprise'"),
        (_non_literal, "不是字串字面值"),
    ],
)
def test_mismatch_is_red(fn: Any, needle: str) -> None:
    problems = check_flywheel_signals(_graph(fn))
    assert any(needle in p for p in problems), problems
    with pytest.raises(AssertionError):
        assert_flywheel_signals(_graph(fn))


def test_check_walks_into_subgraphs() -> None:
    builder = StateGraph(ChatState)
    builder.add_node("flow", _graph(_never_emits))
    builder.add_edge(START, "flow")
    builder.add_edge("flow", END)
    assert any("宣告了 'empty_result'" in p for p in check_flywheel_signals(builder.compile()))


def test_undecorated_graph_has_no_problems() -> None:
    async def plain(state: ChatState) -> dict[str, Any]:
        return {}

    assert check_flywheel_signals(_graph(plain)) == []


@pytest.mark.parametrize("bad", ["", "Bad", "has-dash", "1x"])
def test_subtype_format(bad: str) -> None:
    with pytest.raises(ValueError):
        flywheel_signal(bad)


def test_needs_at_least_one_subtype() -> None:
    with pytest.raises(ValueError):
        flywheel_signal()


async def test_emit_inside_graph_reaches_the_turn_bucket() -> None:
    with collect_pending_signals() as pending:
        await _graph(_emits).ainvoke({"messages": []})
    assert [(p.subtype, p.note, p.node) for p in pending] == [("empty_result", "沒有訊息", "node")]


def test_emit_without_recorder_is_dropped() -> None:
    emit_flywheel_signal("empty_result")  # 沒接紀錄：不出錯
