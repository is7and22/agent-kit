"""端到端：真的 graph 經 `build_copilot_router` 跑幾輪，入口與耗時摘要寫進真的 Postgres，
再由 `build_record_admin_router` 列出、讀單筆、留查看紀錄。

寫入端（`record_turns`）與讀取端（管理端 router）在同一條路上，從呼叫端走到資料表再讀回。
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
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.record import ANSWER_RECORDED_EVENT, record_turns
from dev.chat.record_admin import RecordScope, build_record_admin_router
from dev.chat.state import ChatState
from dev.record import AgentVersion
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

AGENT_ID = "demo"
SCHEMA = "kit_record"
IN_TOKENS, OUT_TOKENS = 21, 8


class _UsageModel(BaseChatModel):
    """固定回一句、帶固定 token 用量的假模型。"""

    @property
    def _llm_type(self) -> str:
        return "fake-usage"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        usage = {"input_tokens": IN_TOKENS, "output_tokens": OUT_TOKENS, "total_tokens": IN_TOKENS + OUT_TOKENS}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="想好了", usage_metadata=usage))])


async def _prepare(state: ChatState) -> dict[str, Any]:
    return {}


@text_reply_node
async def _reply(state: ChatState) -> dict[str, Any]:
    await _UsageModel().ainvoke("想一下")
    text = str(state["messages"][-1].content) if state.get("messages") else ""
    return {"messages": [AIMessage(content=f"收到：{text}")]}


def _flow() -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("prepare", _prepare)
    builder.add_node("reply", _reply)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    user = request.headers.get("x-user", "user-a")
    return {"tenant_id": "tenant-a", "user_id": user, "user_token": "fake-token", "role": "member"}


def _scope(identity: dict[str, Any], agent_id: str) -> RecordScope | None:
    return RecordScope.all_tenants() if identity["user_id"] == "admin-1" else None


def _app(store: PostgresRecordStore) -> FastAPI:
    app = FastAPI()
    app.state.agent = IntentRouter(flows={"main": _flow()}, default_flow="main", checkpointer=MemorySaver())
    app.include_router(
        build_copilot_router(
            get_agent=record_turns(
                lambda r: r.app.state.agent,
                store=lambda r: store,
                version=AgentVersion(graph="graph-v1", prompt="prompt-v1"),
                verify_token=_verify,
                trace_id_of=lambda r: r.headers.get("x-trace-id"),
                entry_of=lambda r: r.headers.get("x-entry"),
            ),
            verify_token=_verify,
            agent_id=AGENT_ID,
        ),
        prefix="/agui",
    )
    app.include_router(
        build_record_admin_router(
            store=lambda r: store,
            verify_token=_verify,
            agent_ids=[AGENT_ID],
            scope_of=_scope,
            trace_links=lambda tid: {"traces": f"https://trace.example.test/{tid}"},
            trace_retention_days=30,
        ),
        prefix="/admin",
    )
    return app


def _events(raw: str) -> list[dict[str, Any]]:
    out = []
    for block in raw.split("\n\n"):
        data = [ln[len("data:") :].lstrip() for ln in block.split("\n") if ln.startswith("data:")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out


async def _ask(client: httpx.AsyncClient, text: str, *, entry: str) -> str:
    resp = await client.post(
        f"/agui/agent/{AGENT_ID}/run",
        json={"threadId": "thread-1", "runId": uuid.uuid4().hex, "messages": [{"role": "user", "content": text}]},
        headers={"x-entry": entry, "x-trace-id": f"trace-{uuid.uuid4().hex[:8]}"},
    )
    assert resp.status_code == 200, resp.text
    recorded = [e for e in _events(resp.text) if e["type"] == "CUSTOM" and e["name"] == ANSWER_RECORDED_EVENT]
    return str(recorded[0]["value"]["answerId"])


async def _access_rows(conninfo: str, answer_id: str) -> list[tuple[str, str]]:
    from psycopg import AsyncConnection

    async with await AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute(
            f"SELECT seq, answer_id, viewer_id FROM {SCHEMA}.access_log WHERE answer_id = %s", (answer_id,)
        )
        return [(r[1], r[2]) for r in sorted(await cur.fetchall())]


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


async def test_turns_to_admin_list_and_detail(store: PostgresRecordStore, scratch_db: str) -> None:
    async with _client(_app(store)) as client:
        first = await _ask(client, "第一題", entry="playground")
        second = await _ask(client, "第二題", entry="web")
        third = await _ask(client, "第三題", entry="mcp")

        # 列出：排除 playground，新的在前
        resp = await client.get(
            f"/admin/agent/{AGENT_ID}/records", params={"excludeEntry": "playground"}, headers={"x-user": "admin-1"}
        )
        assert resp.status_code == 200, resp.text
        rows = resp.json()["records"]
        assert [r["answerId"] for r in rows] == [third, second]
        assert [r["entry"] for r in rows] == ["mcp", "web"]
        assert all(r["totalMs"] is not None and r["traceId"] for r in rows)

        # 分頁：每頁一筆，兩頁走完三筆不重不漏
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(4):
            params: dict[str, Any] = {"limit": 1}
            if cursor:
                params["cursor"] = cursor
            page = (await client.get(f"/admin/agent/{AGENT_ID}/records", params=params, headers={"x-user": "admin-1"})).json()
            seen += [r["answerId"] for r in page["records"]]
            cursor = page["nextCursor"]
            if cursor is None:
                break
        assert seen == [third, second, first]

        # 單筆：耗時摘要的節點與 token 從寫入端一路帶到這裡
        detail = (await client.get(f"/admin/agent/{AGENT_ID}/records/{first}", headers={"x-user": "admin-1"})).json()
        assert (detail["entry"], detail["question"], detail["answer"]) == ("playground", "第一題", "收到：第一題")
        nodes = detail["timing"]["nodes"]
        names = [n["node"] for n in nodes]
        assert names.index("main/prepare") < names.index("main/reply")
        reply = nodes[names.index("main/reply")]
        assert (reply["modelCalls"], reply["inputTokens"], reply["outputTokens"]) == (1, IN_TOKENS, OUT_TOKENS)
        assert sum(n["inputTokens"] for n in nodes) == IN_TOKENS  # 沒有歸到別的節點
        assert detail["traceLinks"]["traces"]["expired"] is False

        assert await _access_rows(scratch_db, first) == [(first, "admin-1")]

        # 看不到的人：兩個端點都 403，也不留紀錄
        assert (await client.get(f"/admin/agent/{AGENT_ID}/records", headers={"x-user": "user-a"})).status_code == 403
        assert (
            await client.get(f"/admin/agent/{AGENT_ID}/records/{first}", headers={"x-user": "user-a"})
        ).status_code == 403
        assert await _access_rows(scratch_db, first) == [(first, "admin-1")]
