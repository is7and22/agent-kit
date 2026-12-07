"""宣告裝飾器的建構期驗證：`@implements`、`@node_io`、`mark_node`、`route_labels`、
`domain_tool`，以及 `extract_text`。打錯名字要在裝飾當下就壞。"""
from __future__ import annotations

from typing import Any, TypedDict

import pytest

from dev.contracts import (
    CHECKPOINT_IDS,
    CHECKPOINT_LABELS,
    Checkpoint,
    Effect,
    domain_tool,
    extract_text,
    implements,
    mark_node,
    node_io,
    route_labels,
)


class _State(TypedDict):
    messages: list[str]
    form_slots: dict[str, str]


def test_checkpoint_labels_cover_every_id() -> None:
    assert set(CHECKPOINT_LABELS) == set(CHECKPOINT_IDS)


def test_implements_accumulates_checkpoints() -> None:
    @implements(Checkpoint.TOOL_CALLING)
    @implements(Checkpoint.ENTITY_EXTRACTION, extracts=("form_slots",))
    def node(state: _State) -> dict[str, Any]:
        return {}

    assert node.__checkpoints__ == [Checkpoint.ENTITY_EXTRACTION, Checkpoint.TOOL_CALLING]  # type: ignore[attr-defined]
    assert node.__checkpoint_extracts__ == ["form_slots"]  # type: ignore[attr-defined]


def test_implements_rejects_unknown_extract_field() -> None:
    with pytest.raises(ValueError, match="不是 _State 的欄位"):

        @implements(Checkpoint.ENTITY_EXTRACTION, extracts=("typo",))
        def node(state: _State) -> dict[str, Any]:
            return {}


def test_implements_extracts_requires_entity_extraction() -> None:
    with pytest.raises(ValueError, match="ENTITY_EXTRACTION"):
        implements(Checkpoint.TOOL_CALLING, extracts=("form_slots",))


def test_node_io_records_declaration() -> None:
    @node_io(summary=" 讀訊息、寫表單 ", label="填表", reads=("messages",), writes={"form_slots": "dict"})
    def node(state: _State) -> dict[str, Any]:
        return {}

    assert node.__node_reads__ == ("messages",)  # type: ignore[attr-defined]
    assert node.__node_writes__ == {"form_slots": "dict"}  # type: ignore[attr-defined]
    assert node.__node_summary__ == "讀訊息、寫表單"  # type: ignore[attr-defined]
    assert node.__node_label__ == "填表"  # type: ignore[attr-defined]


def test_node_io_rejects_unknown_state_key() -> None:
    with pytest.raises(ValueError, match="不是 _State 的欄位"):

        @node_io(summary="s", label="l", reads=("typo",))
        def node(state: _State) -> dict[str, Any]:
            return {}


@pytest.mark.parametrize(("summary", "label"), [("  ", "l"), ("s", "  ")])
def test_node_io_requires_summary_and_label(summary: str, label: str) -> None:
    with pytest.raises(ValueError, match="不可為空白"):
        node_io(summary=summary, label=label)


def test_mark_node_and_route_labels() -> None:
    def node() -> None:
        return None

    marked = mark_node(node, label=" 攔截 ", phase="入口")
    assert marked.__node_label__ == "攔截"  # type: ignore[attr-defined]
    assert marked.__node_phase__ == "入口"  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match="說明是空的"):
        route_labels({"done": " "})


def test_domain_tool_puts_effect_in_metadata() -> None:
    @domain_tool(effect=Effect.WRITE, idempotent=True)
    def create_record(name: str) -> str:
        """建立一筆紀錄。"""
        return name

    assert create_record.metadata == {"effect": "write", "idempotent": True}


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("plain", "plain"),
        ([{"text": "a"}, {"type": "image"}, "b"], "ab"),
        (None, ""),
        (42, "42"),
    ],
)
def test_extract_text(content: object, expected: str) -> None:
    assert extract_text(content) == expected
