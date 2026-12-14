"""端到端：真的 graph 經 `build_copilot_router` 跑一輪，紀錄寫進真的 Postgres。

對照單子驗收：
1. 跑一輪，回答表多一筆，回答 id、對話鍵、trace id、角色都有值；拿掉掛點就一筆都沒有
2. 倒讚 → 訊號表多一筆、進待確認佇列；轉成案例並收下後離開佇列，`dev.eval` 讀得到、跑得動
3. 回答與訊號的 UPDATE、DELETE 被拒；案例改狀態後舊狀態查得到
4. 節點宣告並送出的系統訊號寫進紀錄；宣告驗證是綠的（紅的情況在 chat 的單元測試）
5. 同一個 threadId、兩個使用者，是兩段對話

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
from dev.chat.declare import assert_flywheel_signals, emit_flywheel_signal, flywheel_signal, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.record import ANSWER_RECORDED_EVENT, build_record_router, record_turns
from dev.chat.state import ChatState
from dev.eval.harness import run_cases
from dev.eval.recorded import load_recorded_cases
from dev.record import Actor, AgentVersion, CaseStatus, SignalKind, SignalSource
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

AGENT_ID = "demo"
SCHEMA = "kit_record"
REVIEWER = Actor("reviewer-1", "reviewer")


@text_reply_node
@flywheel_signal("empty_result")
async def _reply(state: ChatState) -> dict[str, Any]:
    text = str(state["messages"][-1].content) if state.get("messages") else ""
    if "查無" in text:
        emit_flywheel_signal("empty_result", note="使用者問的東西查不到")
    return {"messages": [AIMessage(content=f"收到：{text}")]}


def _flow() -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("reply", _reply)
    builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _app(store: PostgresRecordStore, *, hooked: bool = True) -> FastAPI:
    app = FastAPI()
    flow = _flow()
    assert_flywheel_signals(flow)
    app.state.agent = IntentRouter(flows={"reply": flow}, default_flow="reply", checkpointer=MemorySaver())
    get_agent = lambda r: r.app.state.agent  # noqa: E731
    if hooked:
        get_agent = record_turns(
            get_agent,
            store=lambda r: store,
            version=AgentVersion(graph="graph-v1", prompt="prompt-v1"),
            verify_token=_verify,
            trace_id_of=lambda r: r.headers.get("x-trace-id"),
        )
    app.include_router(
        build_copilot_router(get_agent=get_agent, verify_token=_verify, agent_id=AGENT_ID), prefix="/agui"
    )
    app.include_router(
        build_record_router(store=lambda r: store, verify_token=_verify, agent_ids=[AGENT_ID]), prefix="/agui"
    )
    return app


def _events(raw: str) -> list[dict[str, Any]]:
    out = []
    for block in raw.split("\n\n"):
        data = [ln[len("data:") :].lstrip() for ln in block.split("\n") if ln.startswith("data:")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out


async def _ask(client: httpx.AsyncClient, text: str, *, thread: str = "thread-1", user: str = "user-a") -> str | None:
    """跑一輪，回 `answer_recorded` 帶的 answerId（沒有就 None）。"""
    resp = await client.post(
        f"/agui/agent/{AGENT_ID}/run",
        json={"threadId": thread, "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": text}]},
        headers={"x-user": user, "x-trace-id": f"trace-{uuid.uuid4().hex[:8]}"},
    )
    assert resp.status_code == 200, resp.text
    events = _events(resp.text)
    assert events[-1]["type"] == "RUN_FINISHED"
    recorded = [e for e in events if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT]
    return recorded[0]["value"]["answerId"] if recorded else None


async def _count(conninfo: str, table: str) -> int:
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {SCHEMA}.{table}")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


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


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.mark.parametrize("hooked", [True, False])
async def test_one_turn_writes_one_answer(store: PostgresRecordStore, scratch_db: str, hooked: bool) -> None:
    """驗收 1。`hooked=False` 是拿掉掛點：對話照常，紀錄一筆都沒有。"""
    async with _client(_app(store, hooked=hooked)) as client:
        answer_id = await _ask(client, "你好")

    if not hooked:
        assert answer_id is None
        assert await _count(scratch_db, "answers") == 0
        return

    assert await _count(scratch_db, "answers") == 1
    assert answer_id is not None
    answer = await store.get_answer(answer_id)
    assert answer is not None
    assert answer.conversation_key.startswith(f"{AGENT_ID}:tenant-a:user-a:")
    assert answer.trace_id and answer.trace_id.startswith("trace-")
    assert answer.actor_role == "member"
    assert (answer.question, answer.answer, answer.outcome) == ("你好", "收到：你好", "done")


async def test_thumbs_down_to_eval_case(store: PostgresRecordStore, scratch_db: str) -> None:
    """驗收 2 與 3。"""
    async with _client(_app(store)) as client:
        answer_id = await _ask(client, "幫我算一下")
        assert answer_id is not None
        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/feedback",
            json={"answerId": answer_id, "kind": "thumbs_down", "note": "算錯了"},
        )
        assert resp.status_code == 200, resp.text

    assert await _count(scratch_db, "signals") == 1
    (signal,) = await store.signals_of(answer_id)
    assert (signal.kind, signal.source, signal.actor_id, signal.actor_role) == (
        SignalKind.THUMBS_DOWN,
        SignalSource.USER,
        "user-a",
        "member",
    )
    assert [i.answer.answer_id for i in await store.review_queue(agent=AGENT_ID)] == [answer_id]

    case = await store.create_case(
        answer_id, {"final_assert": ["reply.contains=幫我算一下"]}, REVIEWER, reference_answer="正確的算法"
    )
    assert await store.review_queue(agent=AGENT_ID) == []
    accepted = await store.set_case_status(case.case_id, CaseStatus.ACCEPTED, Actor("lead-1", "lead"))

    data = await load_recorded_cases(store, agent=AGENT_ID)
    (item,) = data["items"]
    assert item["input"]["turns"] == [{"role": "user", "content": "幫我算一下"}]
    assert item["metadata"]["reference_answer"] == "正確的算法"
    assert item["metadata"]["source"]["confirmed_role"] == "lead"

    class Adapter:
        async def run_case(self, case: dict[str, Any], *, verbose: bool = False) -> list[dict[str, Any]]:
            question = case["input"]["turns"][0]["content"]
            return [{"turn_index": 0, "state": {"reply": f"收到：{question}"}, "events": []}]

    report = await run_cases(data, Adapter(), cases_file="recorded")
    assert report["summary"] == {"total": 1, "passed": 1, "failed": 0, "capability_probes": []}

    # 驗收 3：回答與訊號不能改不能刪；案例的舊狀態查得到
    from psycopg import AsyncConnection, errors

    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        for statement in (
            f"UPDATE {SCHEMA}.answers SET answer = 'x'",
            f"DELETE FROM {SCHEMA}.answers",
            f"UPDATE {SCHEMA}.signals SET note = 'x'",
            f"DELETE FROM {SCHEMA}.signals",
        ):
            with pytest.raises(errors.RaiseException):
                await conn.execute(statement)
    history = await store.case_history(case.case_id)
    assert [(r.status, r.actor_id) for r in history] == [
        (CaseStatus.PENDING, "reviewer-1"),
        (CaseStatus.ACCEPTED, "lead-1"),
    ]
    assert history[1].revision_id == accepted.revision_id


async def test_declared_system_signal_is_recorded(store: PostgresRecordStore) -> None:
    """驗收 4 的寫入側：節點送出的系統訊號連到這一輪的回答，進待確認佇列。"""
    async with _client(_app(store)) as client:
        quiet = await _ask(client, "你好")
        flagged = await _ask(client, "查無此物")

    assert quiet is not None and flagged is not None
    assert await store.signals_of(quiet) == []
    (signal,) = await store.signals_of(flagged)
    assert (signal.kind, signal.subtype, signal.source) == (SignalKind.SYSTEM, "empty_result", SignalSource.SYSTEM)
    assert (signal.actor_id, signal.actor_role) == ("node:reply", "system")
    assert [i.answer.answer_id for i in await store.review_queue(agent=AGENT_ID)] == [flagged]


async def test_same_thread_two_users(store: PostgresRecordStore) -> None:
    """驗收 5。"""
    async with _client(_app(store)) as client:
        await _ask(client, "甲的問題", user="user-a")
        await _ask(client, "乙的問題", user="user-b")
        mine = (await client.get(f"/agui/agent/{AGENT_ID}/conversations")).json()["conversations"]
        theirs = (await client.get(f"/agui/agent/{AGENT_ID}/conversations", headers={"x-user": "user-b"})).json()[
            "conversations"
        ]
        my_answers = (await client.get(f"/agui/agent/{AGENT_ID}/answers", params={"threadId": "thread-1"})).json()

    assert [(c["threadId"], c["firstQuestion"]) for c in mine] == [("thread-1", "甲的問題")]
    assert [(c["threadId"], c["firstQuestion"]) for c in theirs] == [("thread-1", "乙的問題")]
    assert [a["question"] for a in my_answers["answers"]] == ["甲的問題"]
    (a,) = await store.conversations("user-a")
    (b,) = await store.conversations("user-b")
    assert a.conversation_key != b.conversation_key
