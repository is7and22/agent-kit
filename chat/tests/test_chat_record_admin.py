"""`build_record_admin_router`：權限範圍、404、查看紀錄、追蹤連結。不要資料庫，用記憶體裡的假 store。

篩選與分頁的 SQL 在 `record/tests/test_record_postgres.py`；真的 Postgres 從一輪對話走到管理端讀回
在 `tests/test_record_admin_end_to_end.py`。

對照單子驗收：
5. 讀一次單筆，查看紀錄多一筆，帶回答 id 與讀的人；超過保留天數的連結標已過期、沒有網址
6. 權限突變：看不到的人讀單筆、列出都要 403；範圍是單一租戶時讀別租戶的單筆要 404
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from dev.chat.record_admin import RecordScope, build_record_admin_router
from dev.record import AccessRecord, Actor, Answer, AnswerPage, NodeTiming, ToolCallTarget, TurnKind, TurnTiming

NOW = datetime(2026, 1, 31, 12, 0, tzinfo=UTC)


def _answer(answer_id: str, *, tenant: str = "tenant-a", agent: str = "demo", age_days: int = 0) -> Answer:
    return Answer(
        answer_id=answer_id,
        conversation_key=f"{agent}:{tenant}:user-a:0123456789abcdef",
        client_thread_id="thread-1",
        agent=agent,
        tenant_id=tenant,
        user_id="user-a",
        actor_role="member",
        graph_version="graph-v1",
        prompt_version="prompt-v1",
        trace_id="trace-0001",
        turn_kind=TurnKind.MESSAGE,
        question="問題",
        answer="回答",
        tool_calls=({"name": "lookup", "status": "done"},),
        outcome="done",
        created_at=NOW - timedelta(days=age_days),
        entry="web",
        timing=TurnTiming(total_ms=120, nodes=(NodeTiming("think", 100, 1, 13, 5),)),
    )


class FakeStore:
    def __init__(self, answers: list[Answer], *, fail_access: bool = False) -> None:
        self.answers = answers
        self.accesses: list[AccessRecord] = []
        self.list_calls: list[dict[str, Any]] = []
        self.fail_access = fail_access

    async def get_answer(self, answer_id: str) -> Answer | None:
        return next((a for a in self.answers if a.answer_id == answer_id), None)

    async def record_answer_access(self, viewer: Actor, answer_id: str, *, reason: str | None = None) -> AccessRecord:
        if self.fail_access:
            raise RuntimeError("db down")
        answer = await self.get_answer(answer_id)
        assert answer is not None
        rec = AccessRecord(
            access_id=f"acc-{len(self.accesses) + 1}",
            viewer_id=viewer.user_id,
            viewer_role=viewer.role,
            conversation_key=answer.conversation_key,
            reason=reason,
            created_at=NOW,
            answer_id=answer_id,
        )
        self.accesses.append(rec)
        return rec

    async def answers_of_agent(self, agent: str, **kw: Any) -> AnswerPage:
        self.list_calls.append({"agent": agent, **kw})
        tenants = kw.get("tenant_ids")
        rows = [a for a in self.answers if a.agent == agent and (tenants is None or a.tenant_id in tenants)]
        return AnswerPage(answers=tuple(rows), next_cursor=None)


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": request.headers.get("x-user", "admin-1"), "role": "operator"}


def _scope(identity: dict[str, Any], agent_id: str) -> RecordScope | None:
    return {"admin-1": RecordScope.all_tenants(), "tenant-admin": RecordScope.of("tenant-a")}.get(identity["user_id"])


def _app(store: FakeStore, **overrides: Any) -> FastAPI:
    kwargs: dict[str, Any] = {
        "store": lambda r: store,
        "verify_token": _verify,
        "agent_ids": ["demo"],
        "scope_of": _scope,
        "trace_links": lambda tid: {"traces": f"https://trace.example.test/{tid}"},
        "trace_retention_days": 30,
        "now": lambda: NOW,
    }
    kwargs.update(overrides)
    app = FastAPI()
    app.include_router(build_record_admin_router(**kwargs), prefix="/admin")
    return app


async def _get(app: FastAPI, path: str, *, user: str = "admin-1", **params: Any) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        return await client.get(path, headers={"x-user": user}, params=params)


async def test_detail_records_access_and_returns_full_answer() -> None:
    """驗收 5（留紀錄）。會紅：沒留紀錄。"""
    store = FakeStore([_answer("ans-1")])
    resp = await _get(_app(store), "/admin/agent/demo/records/ans-1")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["answerId"] == "ans-1"
    assert (body["question"], body["answer"], body["outcome"], body["entry"]) == ("問題", "回答", "done", "web")
    assert body["toolCalls"] == [{"name": "lookup", "status": "done"}]
    assert body["version"] == {"graph": "graph-v1", "prompt": "prompt-v1"}
    assert body["timing"] == {
        "totalMs": 120,
        "nodes": [{"node": "think", "durationMs": 100, "modelCalls": 1, "inputTokens": 13, "outputTokens": 5}],
    }
    assert body["traceLinks"] == {"traces": {"url": "https://trace.example.test/trace-0001", "expired": False}}
    (access,) = store.accesses
    assert (access.answer_id, access.viewer_id, access.viewer_role) == ("ans-1", "admin-1", "operator")

    await _get(_app(store), "/admin/agent/demo/records/ans-1")
    assert len(store.accesses) == 2  # 每讀一次都寫一筆


async def test_detail_timing_nodes_carry_effect_and_tool_calls_only_when_present() -> None:
    """節點有 effect 與 tool_calls 才帶 `effect`、`toolCalls`，子圖內節點同樣帶；沒有的節點兩鍵都不出現。

    會紅：沒帶、帶 null，或只處理外層節點。
    """
    answer = _answer("ans-1")
    nodes = (
        NodeTiming("think", 100, 1, 13, 5),
        NodeTiming(
            "tools",
            8,
            tool_calls=(ToolCallTarget("lookup", "T-0001"), ToolCallTarget("list_items")),
            effect="tool_errored",
        ),
        NodeTiming("flow-a/ModelCallLimitMiddleware.before_model", 1, effect="limit_reached"),
    )
    store = FakeStore([dataclasses.replace(answer, timing=TurnTiming(total_ms=120, nodes=nodes))])
    body = (await _get(_app(store), "/admin/agent/demo/records/ans-1")).json()

    plain, tools, inner = body["timing"]["nodes"]
    assert "effect" not in plain and "toolCalls" not in plain
    assert tools["toolCalls"] == [{"name": "lookup", "target": "T-0001"}, {"name": "list_items"}]
    assert tools["effect"] == "tool_errored"
    assert inner["node"] == "flow-a/ModelCallLimitMiddleware.before_model"
    assert inner["effect"] == "limit_reached"
    assert "toolCalls" not in inner


async def test_expired_trace_link_has_no_url() -> None:
    """驗收 5（過期）。會紅：過期還給網址。"""
    store = FakeStore([_answer("old", age_days=31), _answer("recent", age_days=29)])
    old = (await _get(_app(store), "/admin/agent/demo/records/old")).json()
    recent = (await _get(_app(store), "/admin/agent/demo/records/recent")).json()
    assert old["traceLinks"] == {"traces": {"url": None, "expired": True}}
    assert recent["traceLinks"]["traces"]["expired"] is False


async def test_no_trace_links_when_not_injected() -> None:
    store = FakeStore([_answer("ans-1")])
    body = (await _get(_app(store, trace_links=None), "/admin/agent/demo/records/ans-1")).json()
    assert body["traceLinks"] is None


async def test_detail_forbidden_without_scope() -> None:
    """驗收 6（單筆）：看不到的人讀單筆要 403，也不留查看紀錄。權限突變時這條要紅。"""
    store = FakeStore([_answer("ans-1")])
    resp = await _get(_app(store), "/admin/agent/demo/records/ans-1", user="stranger")
    assert resp.status_code == 403
    assert store.accesses == []


async def test_list_forbidden_without_scope() -> None:
    """驗收 6（列出）：看不到的人列出要 403，也不查 store。權限突變時這條要紅。"""
    store = FakeStore([_answer("ans-1")])
    resp = await _get(_app(store), "/admin/agent/demo/records", user="stranger")
    assert resp.status_code == 403
    assert store.list_calls == []


async def test_single_tenant_scope_hides_other_tenant_detail() -> None:
    """協調追加：範圍是單一租戶時讀別租戶的單筆要 404（不透露存不存在）。"""
    store = FakeStore([_answer("mine", tenant="tenant-a"), _answer("theirs", tenant="tenant-b")])
    app = _app(store)
    assert (await _get(app, "/admin/agent/demo/records/mine", user="tenant-admin")).status_code == 200
    resp = await _get(app, "/admin/agent/demo/records/theirs", user="tenant-admin")
    assert resp.status_code == 404
    assert [a.answer_id for a in store.accesses] == ["mine"]


async def test_list_passes_scope_tenants_to_store() -> None:
    store = FakeStore([_answer("mine", tenant="tenant-a"), _answer("theirs", tenant="tenant-b")])
    app = _app(store)
    scoped = (await _get(app, "/admin/agent/demo/records", user="tenant-admin")).json()
    assert [r["answerId"] for r in scoped["records"]] == ["mine"]
    assert store.list_calls[-1]["tenant_ids"] == frozenset({"tenant-a"})
    everyone = (await _get(app, "/admin/agent/demo/records")).json()
    assert {r["tenantId"] for r in everyone["records"]} == {"tenant-a", "tenant-b"}
    assert store.list_calls[-1]["tenant_ids"] is None


async def test_list_row_shape_and_filters_forwarded() -> None:
    store = FakeStore([_answer("ans-1")])
    resp = await _get(
        _app(store),
        "/admin/agent/demo/records",
        excludeEntry="playground",
        outcome="done",
        since="2026-01-01T00:00:00+00:00",
        limit=999,
    )
    assert resp.status_code == 200
    (row,) = resp.json()["records"]
    assert row == {
        "answerId": "ans-1",
        "createdAt": NOW.isoformat(),
        "tenantId": "tenant-a",
        "userId": "user-a",
        "role": "member",
        "entry": "web",
        "question": "問題",
        "outcome": "done",
        "totalMs": 120,
        "traceId": "trace-0001",
    }
    call = store.list_calls[-1]
    assert call["exclude_entries"] == ["playground"] and call["entries"] is None
    assert call["outcomes"] == ["done"]
    assert call["since"] == datetime(2026, 1, 1, tzinfo=UTC)
    assert call["limit"] == 200


async def test_answer_of_other_agent_is_404() -> None:
    store = FakeStore([_answer("other", agent="second")])
    app = _app(store, agent_ids=["demo", "second"])
    assert (await _get(app, "/admin/agent/demo/records/other")).status_code == 404
    assert (await _get(app, "/admin/agent/demo/records/missing")).status_code == 404
    assert (await _get(app, "/admin/agent/unknown/records")).status_code == 404


async def test_access_log_failure_withholds_content() -> None:
    store = FakeStore([_answer("ans-1")], fail_access=True)
    resp = await _get(_app(store), "/admin/agent/demo/records/ans-1")
    assert resp.status_code == 500
    assert "回答" not in resp.text


async def test_async_scope_and_empty_scope() -> None:
    async def scope(identity: dict[str, Any], agent_id: str) -> RecordScope:
        return RecordScope.of() if identity["user_id"] == "nobody" else RecordScope.all_tenants()

    store = FakeStore([_answer("ans-1")])
    app = _app(store, scope_of=scope)
    assert (await _get(app, "/admin/agent/demo/records/ans-1")).status_code == 200
    assert (await _get(app, "/admin/agent/demo/records/ans-1", user="nobody")).status_code == 403


def test_router_rejects_bad_config() -> None:
    with pytest.raises(ValueError):
        build_record_admin_router(store=lambda r: None, verify_token=_verify, agent_ids=[], scope_of=_scope)  # type: ignore[arg-type,return-value]
    with pytest.raises(ValueError):
        build_record_admin_router(
            store=lambda r: None,  # type: ignore[arg-type,return-value]
            verify_token=_verify,
            agent_ids=["demo"],
            scope_of=_scope,
            trace_retention_days=-1,
        )


def test_record_scope_normalizes_and_rejects_string() -> None:
    assert RecordScope(["t1", "t2"]).tenants == frozenset({"t1", "t2"})  # type: ignore[arg-type]
    assert RecordScope.of("t1").covers("t1") and not RecordScope.of("t1").covers("t")
    with pytest.raises(TypeError):
        RecordScope("t1")  # type: ignore[arg-type]


async def test_naive_time_range_is_rejected() -> None:
    store = FakeStore([_answer("ans-1")])
    resp = await _get(_app(store), "/admin/agent/demo/records", since="2026-01-01T00:00:00")
    assert resp.status_code == 422
    assert store.list_calls == []
