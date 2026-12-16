"""依據帶版本（`version`、`readAt`）與管理端單筆的 `changedSince`（`evidence_changed`）。

不要資料庫。真的 Postgres 寫入再讀回在 `tests/test_evidence_version_end_to_end.py`。

對照單子驗收：
1. 三種 kind 各交一項，存進去讀回來一致；kind 錯、commit 39 字、時間沒時區各丟錯。會紅：格式沒驗
2. `evidence_changed` 對 A 回 True、B 回 False、C 丟錯、D 超時：單筆依序 true、false、null、null，HTTP 200。
   會紅：丟錯變 500 或卡住
3. 舊格式 evidence（沒 version）照回，`changedSince` null；列表端點沒有呼叫 `evidence_changed`。
   會紅：舊紀錄壞掉或列表變慢
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from dev.chat.record_admin import EvidenceChanged, RecordScope, build_record_admin_router
from dev.chat.record_part import collect_record_part, submit_record_part
from dev.record import AccessRecord, Actor, Answer, AnswerPage, TurnKind

AGENT_ID = "demo"
SHA = "0123456789abcdef0123456789abcdef01234567"
COMMIT = {
    "source": "repo:fake/demo#docs/adr/0001.md",
    "label": "假的決策紀錄",
    "url": f"https://example.test/fake/demo/blob/{SHA}/docs/adr/0001.md",
    "version": {"kind": "commit", "value": SHA},
    "readAt": "2026-01-02T03:04:05+08:00",
}
UPDATED = {
    "source": "item:fake-1",
    "label": "假的工作項目",
    "version": {"kind": "updated_at", "value": "2026-01-01T00:00:00Z"},
    "readAt": "2026-01-02T03:04:05Z",
}
HASHED = {
    "source": "kb:fake-entry",
    "label": "假的知識條目",
    "excerpt": "一段假的摘錄",
    "version": {"kind": "content_hash", "value": "sha256:" + "ab" * 32},
}
PLAIN = {"source": "row:1", "label": "沒有版本的舊格式"}


def _answer(evidence: tuple[dict[str, Any], ...] | None, answer_id: str = "ans-1") -> Answer:
    return Answer(
        answer_id=answer_id,
        conversation_key="demo:tenant-a:user-a:0123456789abcdef",
        client_thread_id="thread-1",
        agent=AGENT_ID,
        tenant_id="tenant-a",
        user_id="user-a",
        actor_role="member",
        graph_version="g",
        prompt_version="p",
        trace_id=None,
        turn_kind=TurnKind.MESSAGE,
        question="問",
        answer="答",
        tool_calls=(),
        outcome="done",
        created_at=datetime.now(UTC),
        evidence=evidence,
    )


class FakeAdminStore:
    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)

    async def get_answer(self, answer_id: str) -> Answer | None:
        return next((a for a in self.answers if a.answer_id == answer_id), None)

    async def answers_of_agent(self, agent: str, **kwargs: Any) -> AnswerPage:
        return AnswerPage(answers=tuple(self.answers), next_cursor=None)

    async def record_answer_access(self, viewer: Actor, answer_id: str, *, reason: str | None = None) -> AccessRecord:
        return AccessRecord(
            access_id="acc-1",
            viewer_id=viewer.user_id,
            viewer_role=viewer.role,
            conversation_key="",
            reason=reason,
            created_at=datetime.now(UTC),
            answer_id=answer_id,
        )


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": "admin-1", "role": "admin"}


async def _get(
    store: FakeAdminStore, path: str, changed: EvidenceChanged | None, *, timeout: float = 0.3
) -> httpx.Response:
    app = FastAPI()
    app.include_router(
        build_record_admin_router(
            store=lambda r: store,  # type: ignore[arg-type,return-value]  # 假 store 只實作用到的方法
            verify_token=_verify,
            agent_ids=[AGENT_ID],
            scope_of=lambda identity, agent_id: RecordScope.all_tenants(),
            evidence_changed=changed,
            evidence_changed_timeout=timeout,
        ),
        prefix="/admin",
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(f"/admin/agent/{AGENT_ID}{path}")


# 驗收 1：交出時驗格式、照原樣存


def test_three_kinds_merge_across_nodes_and_keep_every_field() -> None:
    """三種 kind 分兩次交（兩個節點），合併後新欄位都在、照交出順序。會紅：合併時丟掉新欄位。"""
    with collect_record_part() as bucket:
        submit_record_part(evidence=[COMMIT, PLAIN])
        submit_record_part(evidence=[UPDATED, HASHED])
    assert bucket.part.evidence == (COMMIT, PLAIN, UPDATED, HASHED)


async def test_three_kinds_read_back_unchanged_from_detail() -> None:
    with collect_record_part() as bucket:
        submit_record_part(evidence=[COMMIT, UPDATED, HASHED])
    store = FakeAdminStore(_answer(bucket.part.evidence))
    resp = await _get(store, "/records/ans-1", None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["evidence"] == [{**e, "changedSince": None} for e in (COMMIT, UPDATED, HASHED)]


def _with(**changes: Any) -> dict[str, Any]:
    return {**COMMIT, **changes}


@pytest.mark.parametrize(
    ("item", "error", "match"),
    [
        (_with(version={"kind": "etag", "value": "x"}), ValueError, "version.kind 只能是"),
        (_with(version={"kind": "commit", "value": SHA[:39]}), ValueError, "40 字 hex"),
        (_with(version={"kind": "commit", "value": SHA[:39] + "g"}), ValueError, "40 字 hex"),
        (_with(version={"kind": "updated_at", "value": "2026-01-01T00:00:00"}), ValueError, "要帶時區"),
        (_with(version={"kind": "updated_at", "value": "昨天"}), ValueError, "不是 ISO 8601"),
        (_with(readAt="2026-01-02T03:04:05"), ValueError, "readAt要帶時區"),
        (_with(readAt=1767294245), TypeError, "readAt要是 ISO 8601 字串"),
        (_with(version={"kind": "content_hash", "value": "ab" * 32}), ValueError, "sha256:"),
        (_with(version={"kind": "content_hash", "value": "sha256:abc"}), ValueError, "sha256:"),
        (_with(version={"kind": "commit"}), ValueError, "version 缺 value"),
        (_with(version={"kind": "commit", "value": SHA, "repo": "x"}), ValueError, "version 有認不得的鍵"),
        (_with(version=SHA), TypeError, "version 要是 dict"),
    ],
)
def test_bad_version_or_read_time_raises_at_submission(item: dict[str, Any], error: type[Exception], match: str) -> None:
    """驗收 1 會紅的那幾種：格式錯當場丟，跟 source、label 空字串一樣，暫存裡什麼都沒進。"""
    with collect_record_part() as bucket:
        with pytest.raises(error, match=match):
            submit_record_part(evidence=[PLAIN, item])
    assert bucket.part.evidence is None


def test_submitted_version_is_copied() -> None:
    version = {"kind": "commit", "value": SHA}
    with collect_record_part() as bucket:
        submit_record_part(evidence=[{**PLAIN, "version": version}])
        version["value"] = "changed"
    assert bucket.part.evidence == ({**PLAIN, "version": {"kind": "commit", "value": SHA}},)


# 驗收 2：單筆問 evidence_changed


async def test_changed_since_true_false_error_timeout_by_position() -> None:
    a, b, c, d = (_with(source=f"repo:fake/demo#{n}.md") for n in "abcd")
    calls: list[tuple[str, str]] = []

    async def changed(agent_id: str, item: Mapping[str, Any]) -> bool | None:
        calls.append((agent_id, item["source"]))
        name = item["source"][-4]
        if name == "c":
            raise RuntimeError("假的來源壞了")
        if name == "d":
            await asyncio.sleep(30)
        return name == "a"

    store = FakeAdminStore(_answer((a, b, c, d, PLAIN)))
    started = time.monotonic()
    resp = await _get(store, "/records/ans-1", changed, timeout=0.3)
    elapsed = time.monotonic() - started

    assert resp.status_code == 200, resp.text
    assert [e["changedSince"] for e in resp.json()["evidence"]] == [True, False, None, None, None]
    assert elapsed < 5, f"慢的那一項拖住整筆：{elapsed:.1f}s"
    # 有 version 的各問一次，帶 agent id；沒有 version 的不問
    assert sorted(calls) == [(AGENT_ID, x["source"]) for x in (a, b, c, d)]


async def test_blocking_sync_callable_is_cut_off_by_the_time_limit() -> None:
    """同步的 `evidence_changed` 卡住也不拖住整筆（放執行緒跑）。"""
    release = threading.Event()

    def changed(agent_id: str, item: Mapping[str, Any]) -> bool | None:
        if item["version"]["kind"] == "commit":
            release.wait(10)
            return True
        return False

    store = FakeAdminStore(_answer((COMMIT, UPDATED)))
    started = time.monotonic()
    try:
        resp = await _get(store, "/records/ans-1", changed, timeout=0.3)
    finally:
        release.set()
    assert resp.status_code == 200, resp.text
    assert [e["changedSince"] for e in resp.json()["evidence"]] == [None, False]
    assert time.monotonic() - started < 5


async def test_sync_callable_returning_awaitable_and_non_bool() -> None:
    async def later() -> bool:
        return True

    def changed(agent_id: str, item: Mapping[str, Any]) -> Any:
        return later() if item["source"] == COMMIT["source"] else "yes"

    store = FakeAdminStore(_answer((COMMIT, HASHED)))
    resp = await _get(store, "/records/ans-1", changed)
    assert resp.status_code == 200, resp.text
    # 不是 bool 的回傳當不知道
    assert [e["changedSince"] for e in resp.json()["evidence"]] == [True, None]


# 驗收 3：舊格式照回、列表不問


async def test_old_evidence_without_version_reads_back_with_null_and_list_never_asks() -> None:
    calls: list[Mapping[str, Any]] = []

    async def changed(agent_id: str, item: Mapping[str, Any]) -> bool | None:
        calls.append(item)
        return True

    store = FakeAdminStore(_answer((PLAIN,)), _answer((COMMIT,), answer_id="ans-2"), _answer(None, answer_id="ans-3"))

    listing = await _get(store, "/records", changed)
    assert listing.status_code == 200, listing.text
    assert calls == []

    old = await _get(store, "/records/ans-1", changed)
    assert old.status_code == 200, old.text
    assert old.json()["evidence"] == [{**PLAIN, "changedSince": None}]
    assert calls == []

    none = await _get(store, "/records/ans-3", changed)
    assert none.status_code == 200 and none.json()["evidence"] is None


def test_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError, match="evidence_changed_timeout"):
        build_record_admin_router(
            store=lambda r: FakeAdminStore(),  # type: ignore[arg-type,return-value]
            verify_token=_verify,
            agent_ids=[AGENT_ID],
            scope_of=lambda identity, agent_id: RecordScope.all_tenants(),
            evidence_changed_timeout=0,
        )
