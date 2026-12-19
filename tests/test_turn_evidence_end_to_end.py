"""端到端：兩個節點各交一部分依據、一個節點交追問，核心合併後寫進真的 Postgres，管理端單筆讀回。

寫入端（`build_copilot_router(recording=...)` 經執行核心）與讀取端（`build_record_admin_router`
的單筆）在同一條路上。要 `AGENT_KIT_TEST_PG_URL`，沒設就跳過。
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router
from dev.chat.citation import Citation, CitationAction, CitationGate, CitationReport, CitedAnswer, Source
from dev.chat.core import RecordingConfig
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.record import ANSWER_RECORDED_EVENT
from dev.chat.record_admin import RecordScope, build_record_admin_router
from dev.chat.record_part import submit_record_part
from dev.chat.state import ChatState
from dev.record import AgentVersion
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

AGENT_ID = "demo"
SCHEMA = "kit_record"
FIRST = [{"source": "row:1", "label": "第一筆"}, {"source": "row:2", "label": "第二筆"}]
SECOND = [{"source": "repo:fake/demo#a.md@0000000", "label": "說明檔", "url": "https://example.test/a"}]
ASKED = {"asked": "要查哪一個？", "candidates": ["甲", "乙"]}


def _flow(*, cite: bool) -> Any:
    async def search(state: ChatState) -> dict[str, Any]:
        if cite:
            submit_record_part(evidence=FIRST)
        return {}

    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        if cite:
            submit_record_part(evidence=SECOND, clarify=ASKED)
        return {"messages": [AIMessage(content="這是回答")]}

    builder = StateGraph(ChatState)
    builder.add_node("search", search)
    builder.add_node("reply", reply)
    builder.add_edge(START, "search")
    builder.add_edge("search", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _app(store: PostgresRecordStore, flow: Any) -> FastAPI:
    agent = IntentRouter(flows={"main": flow}, default_flow="main", checkpointer=MemorySaver())
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            recording=RecordingConfig(
                store=lambda r: store,
                version=AgentVersion(graph="graph-v1", prompt="prompt-v1"),
                trace_id_of=lambda r: None,
            ),
        ),
        prefix="/agui",
    )
    app.include_router(
        build_record_admin_router(
            store=lambda r: store,
            verify_token=_verify,
            agent_ids=[AGENT_ID],
            scope_of=lambda identity, agent_id: RecordScope.all_tenants() if identity["user_id"] == "admin-1" else None,
        ),
        prefix="/admin",
    )
    return app


@pytest.fixture
async def store() -> AsyncIterator[PostgresRecordStore]:
    from psycopg import AsyncConnection, sql
    from psycopg.conninfo import make_conninfo

    name = f"kit_test_{uuid.uuid4().hex[:12]}"
    async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        async with open_postgres_record_store(make_conninfo(PG_URL, dbname=name), schema=SCHEMA, max_size=4) as s:
            yield s
    finally:
        async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


async def _ask_and_read(store: PostgresRecordStore, flow: Any) -> dict[str, Any]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(store, flow)), base_url="http://testserver"
    ) as client:
        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={"threadId": "thread-1", "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": "問"}]},
        )
        assert resp.status_code == 200, resp.text
        events = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
        answer_id = next(e["value"]["answerId"] for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT)
        detail = await client.get(f"/admin/agent/{AGENT_ID}/records/{answer_id}", headers={"x-user": "admin-1"})
        listing = await client.get(f"/admin/agent/{AGENT_ID}/records", headers={"x-user": "admin-1"})
    assert detail.status_code == 200, detail.text
    assert listing.status_code == 200, listing.text
    (row,) = listing.json()["records"]
    assert "evidence" not in row and "clarify" not in row
    return dict(detail.json())


async def test_two_nodes_evidence_reach_table_in_sequence_and_admin_detail(store: PostgresRecordStore) -> None:
    """驗收 1、3：兩部分依據都在、照交出順序，追問原樣；管理端單筆讀得到，列表不帶。"""
    body = await _ask_and_read(store, _flow(cite=True))
    assert body["evidence"] == [{**e, "changedSince": None} for e in (*FIRST, *SECOND)]
    assert body["clarify"] == ASKED


async def test_turn_without_evidence_reads_back_null(store: PostgresRecordStore) -> None:
    """驗收 3：agent 沒交，單筆照實回 null。"""
    body = await _ask_and_read(store, _flow(cite=False))
    assert body["evidence"] is None and body["clarify"] is None


class _MarkingGate(CitationGate):
    async def cited(self, state: ChatState) -> CitedAnswer:
        return CitedAnswer(
            citations=[
                Citation("row:1", "第一筆", excerpt="數量是 5 件"),
                Citation("row:1", "第一筆", excerpt="數量是 50 件\x00\ud800"),
            ],
            sources=[Source("row:1", "假品項的數量是５件。")],
        )

    async def deliver(self, state: ChatState, report: CitationReport) -> dict[str, Any]:
        return {"messages": [AIMessage(content="這是回答")]}

    async def withhold(self, state: ChatState, report: CitationReport) -> dict[str, Any]:
        raise AssertionError("標記不該走到這裡")


async def test_citation_check_reaches_table_and_admin_detail(store: PostgresRecordStore) -> None:
    """引用查核的結果寫進真的資料庫，管理端單筆讀得到。"""
    builder = StateGraph(ChatState)
    builder.add_node("check", _MarkingGate(on_missing=CitationAction.MARK))
    builder.add_edge(START, "check")
    builder.add_edge("check", END)
    body = await _ask_and_read(store, builder.compile())
    assert [e["check"] for e in body["evidence"]] == [
        {"found": True},
        {"found": False, "reason": "來源裡沒有這段內容", "action": "mark"},
    ]
