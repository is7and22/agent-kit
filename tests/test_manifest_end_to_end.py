"""端到端：manifest 從產生走到存檔表、回答的 version 從核心走到回答表與管理端單筆。

1. 啟動時產生 manifest 並存檔；同版本重啟不多一列，改標籤重啟多一列；`/manifest?version=` 讀得回舊版
2. 經核心（`build_copilot_router(recording=...)`）跑一輪：回答表那筆的 version 等於目前 manifest 的 version，
   管理端單筆回應帶 `manifestVersion`

要 `AGENT_KIT_TEST_PG_URL`，沒設就跳過。
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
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
from dev.chat.state import ChatState
from dev.manifest import Manifest, archive_manifest, build_manifest, build_manifest_router
from dev.record import AgentVersion
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

AGENT_ID = "demo"
SCHEMA = "kit_record"

LABELS = """\
[nodes.intercept_turn]
label = "攔截"
domain = "共用"

[nodes.intercept_reply]
label = "攔截回覆"
domain = "共用"

[nodes.classify_intent]
label = "判斷意圖"
domain = "共用"

[nodes.confirm_client_tool_calls]
label = "確認工具呼叫"
domain = "共用"

[nodes.main]
label = "主流程"
domain = "示範"

[nodes."main:reply"]
label = "REPLY_LABEL"
domain = "示範"
emits = ["user"]

[routes.route_after_intercept]
label = "攔截了嗎？"

[routes.route]
label = "走哪個流程？"

[routes.route_after_flow]
label = "流程結束後？"
"""


@text_reply_node
async def _reply(state: ChatState) -> dict[str, Any]:
    text = str(state["messages"][-1].content) if state.get("messages") else ""
    return {"messages": [AIMessage(content=f"收到：{text}")]}


def _agent() -> IntentRouter:
    builder = StateGraph(ChatState)
    builder.add_node("reply", _reply)
    builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    return IntentRouter(flows={"main": builder.compile()}, default_flow="main", checkpointer=MemorySaver())


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _scope(identity: dict[str, Any], agent_id: str) -> RecordScope | None:
    return RecordScope.all_tenants() if identity["user_id"] == "admin-1" else None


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


async def _start(store: PostgresRecordStore, tmp_path: Path, label: str) -> tuple[FastAPI, Manifest]:
    """模擬一次啟動：建 agent、產生 manifest、存檔、掛端點。"""
    agent = _agent()
    path = tmp_path / "node_labels.toml"
    path.write_text(LABELS.replace("REPLY_LABEL", label), encoding="utf-8")
    manifest = build_manifest(agent, labels=path, id=AGENT_ID, name="示範", examples=["問一題"])
    await archive_manifest(store, manifest)

    app = FastAPI()
    app.state.agent = agent
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            manifest=manifest,
            recording=RecordingConfig(
                store=lambda r: store,
                version=AgentVersion(graph="graph-v1", prompt="prompt-v1"),
                trace_id_of=lambda r: r.headers.get("x-trace-id"),
            ),
        ),
        prefix="/agui",
    )
    app.include_router(
        build_manifest_router(manifests={AGENT_ID: manifest}, verify_token=_verify, archive=lambda r: store),
        prefix="/agui",
    )
    app.include_router(
        build_record_admin_router(store=lambda r: store, verify_token=_verify, agent_ids=[AGENT_ID], scope_of=_scope),
        prefix="/admin",
    )
    return app, manifest


async def _count(conninfo: str, table: str) -> int:
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {SCHEMA}.{table}")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_manifest_archive_and_answer_version(store: PostgresRecordStore, scratch_db: str, tmp_path: Path) -> None:
    _, first = await _start(store, tmp_path, "回覆")
    assert await _count(scratch_db, "manifest_versions") == 1
    await _start(store, tmp_path, "回覆")  # 同版本重啟
    assert await _count(scratch_db, "manifest_versions") == 1
    app, current = await _start(store, tmp_path, "回覆使用者")  # 改標籤重啟
    assert await _count(scratch_db, "manifest_versions") == 2
    assert current.version != first.version

    async with _client(app) as client:
        old = await client.get(f"/agui/agent/{AGENT_ID}/manifest?version={first.version}")
        assert old.status_code == 200 and old.json() == first.to_json()
        now = await client.get(f"/agui/agent/{AGENT_ID}/manifest")
        assert now.json() == current.to_json()

        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={"threadId": "thread-1", "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": "第一題"}]},
            headers={"x-trace-id": "trace-0001"},
        )
        events = [json.loads(ln[5:]) for ln in resp.text.splitlines() if ln.startswith("data:")]
        (recorded,) = [e for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT]
        answer_id = recorded["value"]["answerId"]

        assert await _count(scratch_db, "answers") == 1
        answer = await store.get_answer(answer_id)
        assert answer is not None
        assert answer.manifest_version == current.version
        assert answer.entry == "agui"
        assert answer.timing is not None and [n.node for n in answer.timing.nodes][-1] == "main/reply"

        detail = (await client.get(f"/admin/agent/{AGENT_ID}/records/{answer_id}", headers={"x-user": "admin-1"})).json()
        assert detail["manifestVersion"] == current.version
