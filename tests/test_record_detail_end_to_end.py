"""端到端：節點交自訂明細，核心合併後寫進真的 Postgres，從 `RecordStore` 與管理端單筆讀回。

要 `AGENT_KIT_TEST_PG_URL`，沒設就跳過。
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
DETAIL = {"schema": "demo/1", "items": [{"id": "fake-1", "ok": True}]}


def _flow(detail: dict[str, Any] | None) -> Any:
    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        if detail is not None:
            submit_record_part(detail=detail)
        return {"messages": [AIMessage(content="這是回答")]}

    builder = StateGraph(ChatState)
    builder.add_node("reply", reply)
    builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _app(store: PostgresRecordStore, detail: dict[str, Any] | None) -> FastAPI:
    agent = IntentRouter(flows={"main": _flow(detail)}, default_flow="main", checkpointer=MemorySaver())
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


@pytest.mark.parametrize("detail", [DETAIL, None])
async def test_detail_reaches_table_and_both_readers(store: PostgresRecordStore, detail: dict[str, Any] | None) -> None:
    """交出的明細從 `RecordStore` 與管理端單筆讀回都相同，列表不帶；沒交是 None。會紅：讀取沒帶這一欄。"""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(store, detail)), base_url="http://testserver"
    ) as client:
        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={"threadId": "thread-1", "runId": "run-1", "messages": [{"role": "user", "content": "問"}]},
        )
        assert resp.status_code == 200, resp.text
        events = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
        answer_id = next(e["value"]["answerId"] for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT)
        single = await client.get(f"/admin/agent/{AGENT_ID}/records/{answer_id}", headers={"x-user": "admin-1"})
        listing = await client.get(f"/admin/agent/{AGENT_ID}/records", headers={"x-user": "admin-1"})
    answer = await store.get_answer(answer_id)
    assert answer is not None and answer.detail == detail
    assert single.status_code == 200 and single.json()["detail"] == detail
    (row,) = listing.json()["records"]
    assert "detail" not in row
