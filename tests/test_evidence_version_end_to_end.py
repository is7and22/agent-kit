"""端到端：依據帶版本（三種 kind）經核心寫進真的 Postgres，管理端單筆讀回並問 `evidence_changed`。

寫入端（`build_copilot_router(recording=...)` 經執行核心）與讀取端（`build_record_admin_router` 的單筆）
在同一條路上，中間是 jsonb 欄。要 `AGENT_KIT_TEST_PG_URL`，沒設就跳過。
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator, Mapping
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
SHA = "0123456789abcdef0123456789abcdef01234567"
FIRST = [
    {
        "source": "repo:fake/demo#docs/adr/0001.md",
        "label": "假的決策紀錄",
        "url": f"https://example.test/fake/demo/blob/{SHA}/docs/adr/0001.md",
        "version": {"kind": "commit", "value": SHA},
        "readAt": "2026-01-02T03:04:05.123456+08:00",
    },
    {"source": "row:1", "label": "沒有版本的舊格式"},
]
SECOND = [
    {
        "source": "item:fake-1",
        "label": "假的工作項目",
        "version": {"kind": "updated_at", "value": "2026-01-01T00:00:00Z"},
    },
    {
        "source": "kb:fake-entry",
        "label": "假的知識條目",
        "version": {"kind": "content_hash", "value": "sha256:" + "ab" * 32},
        "readAt": "2026-01-02T03:04:05Z",
    },
]


def _flow() -> Any:
    async def search(state: ChatState) -> dict[str, Any]:
        submit_record_part(evidence=FIRST)
        return {}

    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        submit_record_part(evidence=SECOND)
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


async def _changed(agent_id: str, item: Mapping[str, Any]) -> bool | None:
    # 假的判斷：commit 那項說改過，updated_at 那項說沒改，content_hash 那項說不知道
    return {"commit": True, "updated_at": False}.get(item["version"]["kind"])


def _app(store: PostgresRecordStore) -> FastAPI:
    agent = IntentRouter(flows={"main": _flow()}, default_flow="main", checkpointer=MemorySaver())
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
            scope_of=lambda identity, agent_id: RecordScope.all_tenants(),
            evidence_changed=_changed,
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


async def test_versioned_evidence_round_trips_through_postgres_and_detail_asks_changed(
    store: PostgresRecordStore,
) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://testserver") as client:
        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={"threadId": "thread-1", "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": "問"}]},
        )
        assert resp.status_code == 200, resp.text
        events = [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]
        answer_id = next(e["value"]["answerId"] for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT)
        detail = await client.get(f"/admin/agent/{AGENT_ID}/records/{answer_id}", headers={"x-user": "admin-1"})
    assert detail.status_code == 200, detail.text

    stored = await store.get_answer(answer_id)
    assert stored is not None
    assert stored.evidence == (*FIRST, *SECOND)
    assert detail.json()["evidence"] == [
        {**FIRST[0], "changedSince": True},
        {**FIRST[1], "changedSince": None},
        {**SECOND[0], "changedSince": False},
        {**SECOND[1], "changedSince": None},
    ]
