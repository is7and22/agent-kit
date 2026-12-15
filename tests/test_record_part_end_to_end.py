"""端到端：agent 在節點裡交紀錄的那一部分、續答那一輪人的決定，核心合併後寫進真的 Postgres，管理端單筆讀回。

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
from langgraph.types import interrupt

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
RAW = "我的電話是 0900-000-000"
MASKED = "我的電話是 [已遮蔽]"
CITED = [{"name": "cite", "status": "done", "service": "fake-docs", "cited": ["doc-1", "doc-2"]}]
AGENT_ROLE = "fake-reviewer"


async def _mask(state: ChatState) -> dict[str, Any]:
    text = str(state["messages"][-1].content)
    if "擋下" in text:
        submit_record_part(record=False)
    submit_record_part(question=text.replace("0900-000-000", "[已遮蔽]"))
    return {}


async def _decide(state: ChatState) -> dict[str, Any]:
    submit_record_part(role=AGENT_ROLE)
    return {}


@text_reply_node
async def _reply(state: ChatState) -> dict[str, Any]:
    submit_record_part(tool_calls=CITED)
    return {"messages": [AIMessage(content="這是回答")]}


def _flow() -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("mask", _mask)
    builder.add_node("decide", _decide)
    builder.add_node("reply", _reply)
    builder.add_edge(START, "mask")
    builder.add_edge("mask", "decide")
    builder.add_edge("decide", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _scope(identity: dict[str, Any], agent_id: str) -> RecordScope | None:
    return RecordScope.all_tenants() if identity["user_id"] == "admin-1" else None


@text_reply_node
async def _confirm(state: ChatState) -> dict[str, Any]:
    decision = interrupt({"type": "confirm_card", "payload": {}})
    return {"messages": [AIMessage(content="已確認" if isinstance(decision, dict) and decision.get("confirmed") else "已取消")]}


def _confirm_flow() -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("confirm", _confirm)
    builder.add_edge(START, "confirm")
    builder.add_edge("confirm", END)
    return builder.compile()


def _app(store: PostgresRecordStore, flow: Any = None) -> FastAPI:
    app = FastAPI()
    agent = IntentRouter(flows={"main": flow or _flow()}, default_flow="main", checkpointer=MemorySaver())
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
        build_record_admin_router(store=lambda r: store, verify_token=_verify, agent_ids=[AGENT_ID], scope_of=_scope),
        prefix="/admin",
    )
    return app


@pytest.fixture
async def scratch_db() -> AsyncIterator[str]:
    from psycopg import AsyncConnection, sql
    from psycopg.conninfo import make_conninfo

    name = f"kit_test_{uuid.uuid4().hex[:12]}"
    async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(PG_URL, dbname=name)
    finally:
        async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
async def store(scratch_db: str) -> AsyncIterator[PostgresRecordStore]:
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=4) as s:
        yield s


async def _rows(conninfo: str) -> list[str]:
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute(f"SELECT row_to_json(a)::text FROM {SCHEMA}.answers a")
        return [str(r[0]) for r in await cur.fetchall()]


async def _ask(client: httpx.AsyncClient, text: str) -> str | None:
    resp = await client.post(
        f"/agui/agent/{AGENT_ID}/run",
        json={"threadId": "thread-1", "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": text}]},
    )
    assert resp.status_code == 200, resp.text
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            event = json.loads(line[5:])
            if event["type"] == "CUSTOM" and event["name"] == ANSWER_RECORDED_EVENT:
                return str(event["value"]["answerId"])
    return None


async def test_agent_part_reaches_table_and_admin_detail(store: PostgresRecordStore, scratch_db: str) -> None:
    """驗收 1–3 走到資料表：遮蔽後的問題、引用明細、agent 給的角色，管理端單筆讀得到；原文不在任何欄位。"""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://testserver") as client:
        answer_id = await _ask(client, RAW)
        assert answer_id is not None
        resp = await client.get(f"/admin/agent/{AGENT_ID}/records/{answer_id}", headers={"x-user": "admin-1"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["question"] == MASKED
    assert body["toolCalls"] == CITED
    assert body["role"] == AGENT_ROLE
    (row,) = await _rows(scratch_db)
    assert "0900-000-000" not in row


async def test_record_false_leaves_table_empty(store: PostgresRecordStore, scratch_db: str) -> None:
    """驗收 4 走到資料表：交了 record=False 的那一輪零筆、不送 answer_recorded。"""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://testserver") as client:
        assert await _ask(client, "請擋下這一輪") is None
    assert await _rows(scratch_db) == []


async def test_decision_reaches_table_and_matches_interrupt_row(store: PostgresRecordStore) -> None:
    """驗收 5 走到資料表：續答那筆的決定由管理端單筆讀得到，`interruptId` 對得上中斷那筆的 `interruptIds`。"""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(store, _confirm_flow())), base_url="http://testserver"
    ) as client:
        body: dict[str, Any] = {"threadId": "thread-9", "runId": "r1", "messages": [{"role": "user", "content": "開始"}]}
        first = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
        events = [json.loads(line[5:]) for line in first.text.splitlines() if line.startswith("data:")]
        (card,) = events[-1]["outcome"]["interrupts"]
        paused_id = next(e["value"]["answerId"] for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT)
        payload = {"confirmed": True, "reason": "確認過了"}
        second = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={**body, "runId": "r2", "resume": [{"interruptId": card["id"], "status": "resolved", "payload": payload}]},
        )
        events = [json.loads(line[5:]) for line in second.text.splitlines() if line.startswith("data:")]
        resumed_id = next(e["value"]["answerId"] for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT)
        admin = {"x-user": "admin-1"}
        paused = (await client.get(f"/admin/agent/{AGENT_ID}/records/{paused_id}", headers=admin)).json()
        resumed = (await client.get(f"/admin/agent/{AGENT_ID}/records/{resumed_id}", headers=admin)).json()

    assert paused["outcome"] == "interrupt" and paused["interruptIds"] == [card["id"]] and paused["decision"] is None
    decision = resumed["decision"]
    assert resumed["turnKind"] == "resume" and resumed["threadId"] == paused["threadId"]
    assert {k: decision[k] for k in ("userId", "role", "interruptId", "action")} == {
        "userId": "user-a",
        "role": "member",
        "interruptId": card["id"],
        "action": "confirm",
    }
    assert decision["reason"] == "確認過了" and "edited" not in decision and decision["decidedAt"]
