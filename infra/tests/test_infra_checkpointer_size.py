"""`open_postgres_checkpointer` 的寫入大小警告。

要 Postgres 的測試讀 `AGENT_KIT_TEST_PG_URL`，沒設就跳過；每個測試建一個不重複名字的資料庫，
結束時刪掉。
"""

from __future__ import annotations

import operator
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Annotated, Any, TypedDict, cast

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from loguru import logger
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo

import dev.infra.checkpointer as cpmod
from dev.infra.checkpointer import INLINE_PART, SizeWarningPostgresSaver, open_postgres_checkpointer

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
needs_pg = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

KIB = 1024
LIMIT = 256 * KIB


@pytest.fixture
async def scratch_db() -> AsyncIterator[str]:
    name = f"kit_test_{uuid.uuid4().hex[:12]}"
    async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(PG_URL, dbname=name)
    finally:
        async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def warnings() -> Iterator[list[dict[str, Any]]]:
    """收 checkpointer 記的 warning（loguru record 的 message 與 extra）。"""
    got: list[dict[str, Any]] = []

    def sink(message: Any) -> None:
        record = message.record
        if record["level"].name == "WARNING" and "[Checkpointer]" in record["message"]:
            got.append({"message": record["message"], **record["extra"]})

    handler = logger.add(sink, level="WARNING")
    try:
        yield got
    finally:
        logger.remove(handler)


class DocState(TypedDict):
    doc: str
    n: int


def _two_node_graph(cp: SizeWarningPostgresSaver) -> Any:
    g = StateGraph(DocState)
    g.add_node("first", lambda s: {"n": s["n"] + 1})
    g.add_node("second", lambda s: {"n": s["n"] + 1})
    g.add_edge(START, "first")
    g.add_edge("first", "second")
    g.add_edge("second", END)
    return g.compile(checkpointer=cp)


def _thread() -> dict[str, Any]:
    return {"configurable": {"thread_id": f"t-{uuid.uuid4().hex[:8]}"}}


@needs_pg
async def test_large_state_logs_size_and_limit(scratch_db: str, warnings: list[dict[str, Any]]) -> None:
    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=LIMIT) as cp:
        config = _thread()
        await _two_node_graph(cp).ainvoke({"doc": "x" * (300 * KIB), "n": 0}, config)
    assert warnings
    w = warnings[0]
    assert w["size"] > LIMIT
    assert w["limit"] == LIMIT
    assert str(w["size"]) in w["message"]
    assert str(LIMIT) in w["message"]
    assert w["thread"] == config["configurable"]["thread_id"]
    # 字串是內聯值：輸入之後每一步的 checkpoint 都在 JSONB 欄帶著整段，靠 JSONB 的量測才記得到
    inline = [x for x in warnings if x["kind"] == "checkpoint" and x["top"].startswith(INLINE_PART)]
    assert len(inline) >= 2


@needs_pg
async def test_measures_utf8_bytes_not_characters(scratch_db: str, warnings: list[dict[str, Any]]) -> None:
    """中文一字三個位元組：100 Ki 個字是 300 KiB，要記；用字數估會漏掉。"""
    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=LIMIT) as cp:
        await _two_node_graph(cp).ainvoke({"doc": "字" * (100 * KIB), "n": 0}, _thread())
    assert warnings


@needs_pg
async def test_under_limit_logs_nothing(scratch_db: str, warnings: list[dict[str, Any]]) -> None:
    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=LIMIT) as cp:
        await _two_node_graph(cp).ainvoke({"doc": "x" * (200 * KIB), "n": 0}, _thread())
    assert warnings == []


def _drop(_old: str, _new: str) -> str:
    """分支寫進來的大字串不留在 state：之後的 checkpoint 不帶它。"""
    return ""


class FanState(TypedDict):
    items: list[int]
    done: Annotated[list[int], operator.add]
    scratch: Annotated[str, _drop]


class WorkerInput(TypedDict):
    item: int


@needs_pg
async def test_send_branch_writes_are_measured(scratch_db: str, warnings: list[dict[str, Any]]) -> None:
    """大資料只在 `Send` 展開的分支寫入裡出現：靠 `aput_writes` 才量得到。"""

    def fan_out(s: FanState) -> list[Send]:
        return [Send("worker", {"item": i}) for i in s["items"]]

    def worker(s: WorkerInput) -> dict[str, Any]:
        return {"scratch": "y" * (300 * KIB), "done": [s["item"]]}

    g = StateGraph(FanState)
    g.add_node("worker", worker)  # type: ignore[call-overload]
    g.add_conditional_edges(START, fan_out, ["worker"])
    g.add_edge("worker", END)

    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=LIMIT) as cp:
        result = await g.compile(checkpointer=cp).ainvoke({"items": [1, 2], "done": [], "scratch": ""}, _thread())
    assert sorted(result["done"]) == [1, 2]
    assert result["scratch"] == ""
    # 大資料只在分支寫入，checkpoint 本身沒有超過
    assert [w["kind"] for w in warnings] == ["writes", "writes"]
    assert all(w["size"] > LIMIT for w in warnings)


@needs_pg
async def test_measure_failure_does_not_block_write(
    scratch_db: str, monkeypatch: pytest.MonkeyPatch, warnings: list[dict[str, Any]]
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("量測壞了")

    monkeypatch.setattr(cpmod, "_count", boom)
    monkeypatch.setattr(cpmod, "_check_size", boom)
    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=LIMIT) as cp:
        config = _thread()
        graph = _two_node_graph(cp)
        await graph.ainvoke({"doc": "x" * (300 * KIB), "n": 0}, config)
        state = await graph.aget_state(config)
    assert state.values["n"] == 2
    assert len(state.values["doc"]) == 300 * KIB
    assert warnings == []


@needs_pg
async def test_zero_disables_warning(scratch_db: str, warnings: list[dict[str, Any]]) -> None:
    async with open_postgres_checkpointer(scratch_db, max_size=4, warn_bytes=0) as cp:
        await _two_node_graph(cp).ainvoke({"doc": "x" * (300 * KIB), "n": 0}, _thread())
    assert warnings == []


def test_negative_warn_bytes_rejected() -> None:
    with pytest.raises(ValueError, match="warn_bytes"):
        SizeWarningPostgresSaver(cast(Any, None), warn_bytes=-1)
