"""`PostgresRecordStore`：寫入、查詢、只增不改。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from dev.record import (
    Actor,
    AgentVersion,
    CaseConflict,
    CaseStatus,
    NewAnswer,
    SignalKind,
    SignalSource,
    TurnKind,
)
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

SCHEMA = "kit_record"
VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
MEMBER_A = Actor("user-a", "member")
MEMBER_B = Actor("user-b", "member")
REVIEWER = Actor("reviewer-1", "reviewer")


def _key(user: str, thread_hash: str = "0123456789abcdef", agent: str = "demo") -> str:
    return f"{agent}:tenant-a:{user}:{thread_hash}"


def _new(actor: Actor, *, key: str | None = None, question: str = "問題", answer: str = "回答") -> NewAnswer:
    return NewAnswer(
        conversation_key=key or _key(actor.user_id),
        client_thread_id="thread-1",
        tenant_id="tenant-a",
        actor=actor,
        version=VERSION,
        trace_id="trace-0001",
        turn_kind=TurnKind.MESSAGE,
        question=question,
        answer=answer,
        tool_calls=({"name": "lookup", "status": "done"},),
        outcome="done",
    )


@pytest.fixture
async def store(scratch_db: str) -> AsyncIterator[PostgresRecordStore]:
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=4) as s:
        yield s


async def test_answer_round_trip(store: PostgresRecordStore) -> None:
    written = await store.add_answer(_new(MEMBER_A))
    read = await store.get_answer(written.answer_id)
    assert read == written
    assert read.agent == "demo" and read.tenant_id == "tenant-a" and read.user_id == "user-a"
    assert read.actor_role == "member"
    assert read.trace_id == "trace-0001"
    assert read.tool_calls == ({"name": "lookup", "status": "done"},)
    assert read.created_at.microsecond % 1000 == 0  # 毫秒精度


async def test_setup_is_idempotent(scratch_db: str) -> None:
    for _ in range(2):
        async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2):
            pass


def test_schema_name_is_validated() -> None:
    with pytest.raises(ValueError):
        PostgresRecordStore(None, schema="Bad-Name")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE {s}.answers SET answer = 'changed'",
        "DELETE FROM {s}.answers",
        "TRUNCATE {s}.answers CASCADE",
        "UPDATE {s}.signals SET note = 'changed'",
        "DELETE FROM {s}.signals",
        "UPDATE {s}.eval_cases SET status = 'rejected'",
        "DELETE FROM {s}.eval_cases",
        "UPDATE {s}.access_log SET reason = 'changed'",
        "DELETE FROM {s}.access_log",
    ],
)
async def test_tables_are_append_only(store: PostgresRecordStore, scratch_db: str, statement: str) -> None:
    from psycopg import AsyncConnection, errors

    answer = await store.add_answer(_new(MEMBER_A))
    await store.add_signal(answer.answer_id, SignalKind.THUMBS_DOWN, MEMBER_A, note="不對")
    await store.create_case(answer.answer_id, {"final_assert": []}, REVIEWER)
    await store.record_access(REVIEWER, answer.conversation_key, reason="稽核")

    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        with pytest.raises(errors.RaiseException, match="append-only"):
            await conn.execute(statement.format(s=SCHEMA))

    # 擋下之後資料原樣還在
    assert (await store.get_answer(answer.answer_id)) == answer
    assert len(await store.signals_of(answer.answer_id)) == 1


async def test_signal_source_follows_kind(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A))
    down = await store.add_signal(answer.answer_id, SignalKind.THUMBS_DOWN, MEMBER_A, note="答非所問")
    system = await store.add_signal(
        answer.answer_id, SignalKind.SYSTEM, Actor("node:search", "system"), subtype="empty_result"
    )
    assert (down.source, down.actor_role, down.note) == (SignalSource.USER, "member", "答非所問")
    assert (system.source, system.subtype) == (SignalSource.SYSTEM, "empty_result")
    assert [s.signal_id for s in await store.signals_of(answer.answer_id)] == [down.signal_id, system.signal_id]


async def test_signal_on_missing_answer(store: PostgresRecordStore) -> None:
    with pytest.raises(LookupError):
        await store.add_signal("no-such-answer", SignalKind.REGENERATE, MEMBER_A)


async def test_review_queue(store: PostgresRecordStore) -> None:
    down = await store.add_answer(_new(MEMBER_A, question="倒讚的"))
    regen = await store.add_answer(_new(MEMBER_A, question="重新產生的"))
    system = await store.add_answer(_new(MEMBER_B, question="系統訊號的"))
    other_agent = await store.add_answer(_new(MEMBER_A, key=_key("user-a", agent="other"), question="別的 agent"))
    await store.add_answer(_new(MEMBER_A, question="沒訊號的"))

    await store.add_signal(down.answer_id, SignalKind.THUMBS_DOWN, MEMBER_A)
    await store.add_signal(regen.answer_id, SignalKind.REGENERATE, MEMBER_A)
    await store.add_signal(system.answer_id, SignalKind.SYSTEM, Actor("node:x", "system"), subtype="low_score")
    await store.add_signal(other_agent.answer_id, SignalKind.THUMBS_DOWN, MEMBER_A)

    queue = await store.review_queue(agent="demo")
    assert [i.answer.answer_id for i in queue] == [system.answer_id, down.answer_id]
    assert [s.kind for s in queue[1].signals] == [SignalKind.THUMBS_DOWN]
    assert {i.answer.answer_id for i in await store.review_queue()} == {
        down.answer_id,
        system.answer_id,
        other_agent.answer_id,
    }

    await store.create_case(down.answer_id, {"final_assert": []}, REVIEWER)
    assert [i.answer.answer_id for i in await store.review_queue(agent="demo")] == [system.answer_id]


async def test_case_status_change_keeps_history(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A))
    expected = {"final_assert": ["reply.exists=true"]}
    first = await store.create_case(answer.answer_id, expected, REVIEWER, reference_answer="正解")
    assert first.status is CaseStatus.PENDING and first.supersedes is None

    approver = Actor("reviewer-2", "lead")
    second = await store.set_case_status(first.case_id, CaseStatus.ACCEPTED, approver)
    assert second.supersedes == first.revision_id
    assert (second.actor_id, second.actor_role) == ("reviewer-2", "lead")
    assert second.expected_output == expected and second.reference_answer == "正解"

    history = await store.case_history(first.case_id)
    assert [r.status for r in history] == [CaseStatus.PENDING, CaseStatus.ACCEPTED]
    assert history[0] == first  # 舊狀態原樣留著
    assert [c.revision_id for c in await store.current_cases()] == [second.revision_id]
    assert await store.current_cases(status=CaseStatus.PENDING) == []

    with pytest.raises(ValueError):
        await store.set_case_status(first.case_id, CaseStatus.ACCEPTED, approver)
    with pytest.raises(LookupError):
        await store.set_case_status("no-such-case", CaseStatus.ACCEPTED, approver)


async def test_one_case_per_answer(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A))
    await store.create_case(answer.answer_id, {}, REVIEWER)
    with pytest.raises(CaseConflict):
        await store.create_case(answer.answer_id, {}, REVIEWER)


async def test_revision_chain_cannot_fork(store: PostgresRecordStore, scratch_db: str) -> None:
    """兩筆異動指向同一個舊版本：資料庫擋第二筆（兩人同時改時後到的那筆）。"""
    from psycopg import AsyncConnection, errors

    answer = await store.add_answer(_new(MEMBER_A))
    first = await store.create_case(answer.answer_id, {}, REVIEWER)
    await store.set_case_status(first.case_id, CaseStatus.ACCEPTED, REVIEWER)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        with pytest.raises(errors.UniqueViolation):
            await conn.execute(
                f"INSERT INTO {SCHEMA}.eval_cases (revision_id, case_id, answer_id, status, expected_output,"
                " actor_id, actor_role, supersedes) VALUES ('fork', %s, %s, 'rejected', '{}', 'x', 'y', %s)",
                (first.case_id, answer.answer_id, first.revision_id),
            )


async def test_accepted_cases_shape(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A, question="問一句"))
    case = await store.create_case(answer.answer_id, {"final_assert": []}, REVIEWER, reference_answer="正解")
    assert await store.accepted_cases() == []
    await store.set_case_status(case.case_id, CaseStatus.ACCEPTED, REVIEWER)
    (row,) = await store.accepted_cases(agent="demo")
    assert row["case_id"] == case.case_id
    assert row["question"] == "問一句"
    assert row["reference_answer"] == "正解"
    assert row["confirmed_by"] == "reviewer-1" and row["confirmed_role"] == "reviewer"
    assert isinstance(row["confirmed_at"], str)
    assert await store.accepted_cases(agent="other") == []

    await store.set_case_status(case.case_id, CaseStatus.REJECTED, REVIEWER)
    assert await store.accepted_cases() == []


async def test_same_thread_two_users_are_two_conversations(store: PostgresRecordStore) -> None:
    await store.add_answer(_new(MEMBER_A, question="甲問"))
    await store.add_answer(_new(MEMBER_A, question="甲又問"))
    await store.add_answer(_new(MEMBER_B, question="乙問"))

    (a,) = await store.conversations("user-a")
    (b,) = await store.conversations("user-b")
    assert a.conversation_key != b.conversation_key
    assert (a.first_question, a.answer_count) == ("甲問", 2)
    assert (b.first_question, b.answer_count) == ("乙問", 1)
    assert [x.question for x in await store.answers_of(a.conversation_key)] == ["甲問", "甲又問"]
    assert await store.conversations("user-a", agent="other") == []
    assert await store.conversations("user-a", tenant_id="tenant-z") == []


async def test_user_id_with_colons(store: PostgresRecordStore) -> None:
    actor = Actor("provider:42", "member")
    new = NewAnswer(
        conversation_key="demo:org:1:provider:42:0123456789abcdef",
        client_thread_id="thread-1",
        tenant_id="org:1",
        actor=actor,
        version=VERSION,
        trace_id=None,
        turn_kind=TurnKind.MESSAGE,
        question="q",
        answer="a",
        tool_calls=(),
        outcome="done",
    )
    written = await store.add_answer(new)
    assert (written.tenant_id, written.user_id) == ("org:1", "provider:42")
    (c,) = await store.conversations("provider:42", tenant_id="org:1")
    assert c.conversation_key == new.conversation_key
    await store.record_access(REVIEWER, new.conversation_key)


async def test_access_log(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A))
    record = await store.record_access(REVIEWER, answer.conversation_key, reason="處理倒讚")
    assert (record.viewer_id, record.viewer_role, record.reason) == ("reviewer-1", "reviewer", "處理倒讚")
    assert await store.accesses_of(answer.conversation_key) == [record]
