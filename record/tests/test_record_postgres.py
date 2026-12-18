"""`PostgresRecordStore`：寫入、查詢、只增不改。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest

from dev.record import (
    Actor,
    AgentVersion,
    CaseConflict,
    CaseStatus,
    NewAnswer,
    NodeTiming,
    SignalKind,
    SignalSource,
    TurnKind,
    TurnTiming,
)
from dev.record.model import Decision, DecisionAction
from dev.record.postgres import PostgresRecordStore, open_postgres_record_store

SCHEMA = "kit_record"
VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
MEMBER_A = Actor("user-a", "member")
MEMBER_B = Actor("user-b", "member")
REVIEWER = Actor("reviewer-1", "reviewer")


def _key(user: str, thread_hash: str = "0123456789abcdef", agent: str = "demo") -> str:
    return f"{agent}:tenant-a:{user}:{thread_hash}"


def _new(
    actor: Actor,
    *,
    key: str | None = None,
    question: str = "問題",
    answer: str = "回答",
    entry: str | None = None,
    outcome: str = "done",
    timing: TurnTiming | None = None,
) -> NewAnswer:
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
        outcome=outcome,
        entry=entry,
        timing=timing,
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


# ── 入口、耗時摘要、依 agent 列出、依單筆留查看紀錄 ──────────────────

TIMING = TurnTiming(
    total_ms=340,
    nodes=(NodeTiming("fetch", 20), NodeTiming("flow/draft", 300, 2, 120, 40), NodeTiming("fetch", 10)),
)


async def test_entry_and_timing_round_trip(store: PostgresRecordStore) -> None:
    written = await store.add_answer(_new(MEMBER_A, entry="web", timing=TIMING))
    read = await store.get_answer(written.answer_id)
    assert read == written
    assert read.entry == "web"
    assert read.timing == TIMING  # 順序與重複的節點都保留

    bare = await store.add_answer(_new(MEMBER_A))
    assert (bare.entry, bare.timing) == (None, None)


async def test_answers_of_agent_filters(store: PostgresRecordStore) -> None:
    """驗收 4（篩選）。會紅：篩選沒套用。"""
    # 寫入時間是毫秒精度，隔幾毫秒寫，時間範圍的比較才不會撞在同一毫秒
    play = await store.add_answer(_new(MEMBER_A, entry="playground", outcome="done"))
    await asyncio.sleep(0.005)
    web = await store.add_answer(_new(MEMBER_A, entry="web", outcome="error"))
    await asyncio.sleep(0.005)
    mcp = await store.add_answer(_new(MEMBER_B, entry="mcp", outcome="cancelled"))
    await store.add_answer(_new(MEMBER_A, key=_key("user-a", agent="other"), entry="web"))

    async def ids(**kw: object) -> list[str]:
        page = await store.answers_of_agent("demo", **kw)  # type: ignore[arg-type]
        return [a.answer_id for a in page.answers]

    assert await ids() == [mcp.answer_id, web.answer_id, play.answer_id]  # 新的在前，不含別的 agent
    assert await ids(exclude_entries=["playground"]) == [mcp.answer_id, web.answer_id]
    assert await ids(entries=["playground", "web"]) == [web.answer_id, play.answer_id]
    assert await ids(outcomes=["error"]) == [web.answer_id]
    assert await ids(tenant_ids=["tenant-a"]) == [mcp.answer_id, web.answer_id, play.answer_id]
    assert await ids(tenant_ids=["tenant-b"]) == []
    assert await ids(tenant_ids=[]) == []

    assert await ids(since=web.created_at) == [mcp.answer_id, web.answer_id]
    assert await ids(until=web.created_at) == [play.answer_id]
    assert await ids(since=mcp.created_at + timedelta(seconds=1)) == []


async def test_exclude_entries_keeps_answers_without_entry(store: PostgresRecordStore) -> None:
    """`NOT IN` 遇到 NULL 會把沒有入口的回答一起濾掉；排除某入口時它們要留著。"""
    none = await store.add_answer(_new(MEMBER_A))
    await store.add_answer(_new(MEMBER_A, entry="playground"))
    page = await store.answers_of_agent("demo", exclude_entries=["playground"])
    assert [a.answer_id for a in page.answers] == [none.answer_id]


async def test_answers_of_agent_pages(store: PostgresRecordStore) -> None:
    """驗收 4（分頁）。會紅：分頁重複或漏。"""
    written = [await store.add_answer(_new(MEMBER_A, question=f"q{i}")) for i in range(5)]
    first = await store.answers_of_agent("demo", limit=3)
    assert first.next_cursor is not None
    second = await store.answers_of_agent("demo", limit=3, cursor=first.next_cursor)
    assert second.next_cursor is None
    seen = [a.answer_id for a in (*first.answers, *second.answers)]
    assert seen == [a.answer_id for a in reversed(written)]  # 不重不漏、新的在前

    exact = await store.answers_of_agent("demo", limit=5)
    assert len(exact.answers) == 5 and exact.next_cursor is None

    with pytest.raises(ValueError):
        await store.answers_of_agent("demo", cursor="not-a-cursor")


async def test_answer_access_log(store: PostgresRecordStore) -> None:
    answer = await store.add_answer(_new(MEMBER_A))
    rec = await store.record_answer_access(REVIEWER, answer.answer_id, reason="稽核")
    assert (rec.answer_id, rec.viewer_id, rec.viewer_role, rec.conversation_key) == (
        answer.answer_id,
        "reviewer-1",
        "reviewer",
        answer.conversation_key,
    )
    assert await store.accesses_of_answer(answer.answer_id) == [rec]
    # 依對話查也看得到；依對話記的那種 answer_id 是 None
    by_conversation = await store.record_access(REVIEWER, answer.conversation_key)
    assert by_conversation.answer_id is None
    assert await store.accesses_of(answer.conversation_key) == [rec, by_conversation]

    with pytest.raises(LookupError):
        await store.record_answer_access(REVIEWER, "no-such-answer")


async def _create_old_tables(conninfo: str) -> None:
    """建加欄位之前的表：同一份 CREATE TABLE，不跑補欄位，掛同樣的觸發器。"""
    from psycopg import AsyncConnection, sql

    from dev.record.postgres import _DDL, _TRIGGERS, TABLES

    async with await AsyncConnection.connect(conninfo, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(SCHEMA)))
        await conn.execute(sql.SQL(_DDL).format(s=sql.Identifier(SCHEMA)))  # type: ignore[arg-type]
        for table in TABLES:
            await conn.execute(
                sql.SQL(_TRIGGERS).format(  # type: ignore[arg-type]
                    s=sql.Identifier(SCHEMA),
                    table=sql.Identifier(table),
                    row_trigger=sql.Identifier(f"{table}_append_only"),
                    truncate_trigger=sql.Identifier(f"{table}_no_truncate"),
                )
            )


async def test_old_tables_without_setup_still_record(scratch_db: str) -> None:
    """`setup=False` 的部署先升 kit、還沒補欄位：回答照寫（不帶入口與摘要），不會每一輪都失敗。"""
    await _create_old_tables(scratch_db)
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(_new(MEMBER_A, entry="web", timing=TIMING))
        assert (written.entry, written.timing) == (None, None)
        assert (await store.get_answer(written.answer_id)) == written


async def test_setup_upgrades_old_tables(scratch_db: str) -> None:
    """驗收 7：沒有新欄位的舊表跑 `setup()` 後補上，跑兩次不出錯，觸發器還在。

    會紅：補欄位失敗或觸發器不見。
    """
    from psycopg import AsyncConnection, errors, sql

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = %s AND column_name IN ('entry', 'timing')",
            (SCHEMA,),
        )
        assert (await cur.fetchone())[0] == 0  # type: ignore[index]
        await conn.execute(
            sql.SQL(
                "INSERT INTO {}.answers (answer_id, conversation_key, client_thread_id, agent, tenant_id, user_id,"
                " actor_role, graph_version, prompt_version, turn_kind, question, answer, tool_calls, outcome)"
                " VALUES ('old-1', 'demo:tenant-a:user-a:0123456789abcdef', 't', 'demo', 'tenant-a', 'user-a',"
                " 'member', 'g', 'p', 'message', '舊問題', '舊回答', '[]', 'done')"
            ).format(sql.Identifier(SCHEMA))
        )

    for _ in range(2):
        async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2) as store:
            old = await store.get_answer("old-1")
            assert old is not None and (old.entry, old.timing) == (None, None)
            new = await store.add_answer(_new(MEMBER_A, entry="web", timing=TIMING))
            assert (await store.get_answer(new.answer_id)) == new
            await store.record_answer_access(REVIEWER, "old-1")

    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        for statement in (
            "UPDATE {s}.answers SET entry = 'changed'",
            "UPDATE {s}.answers SET timing = '{{}}'",
            "UPDATE {s}.access_log SET answer_id = NULL",
        ):
            with pytest.raises(errors.RaiseException, match="append-only"):
                await conn.execute(statement.format(s=SCHEMA))


async def test_manifest_version_round_trip(store: PostgresRecordStore) -> None:
    """回答的 version 欄由寫入端帶、讀取端讀回；沒帶時是 None。"""
    with_version = await store.add_answer(replace(_new(MEMBER_A), manifest_version="0123456789abcdef"))
    without = await store.add_answer(_new(MEMBER_A))
    assert (await store.get_answer(with_version.answer_id)).manifest_version == "0123456789abcdef"  # type: ignore[union-attr]
    assert (await store.get_answer(without.answer_id)).manifest_version is None  # type: ignore[union-attr]


async def test_manifest_archive_is_append_only(store: PostgresRecordStore, scratch_db: str) -> None:
    """同版本不重存、不同版本多一列、存了讀得回；UPDATE 與 DELETE 被擋。"""
    from psycopg import AsyncConnection, errors

    first = {"id": "demo", "version": "0123456789abcdef", "nodes": []}
    assert await store.save_manifest("demo", "0123456789abcdef", first) is True
    assert await store.save_manifest("demo", "0123456789abcdef", {"changed": True}) is False
    assert await store.save_manifest("demo", "fedcba9876543210", {"id": "demo"}) is True
    assert await store.get_manifest("demo", "0123456789abcdef") == first
    assert await store.get_manifest("demo", "no-such-version") is None
    assert await store.get_manifest("other", "0123456789abcdef") is None

    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {SCHEMA}.manifest_versions")
        assert (await cur.fetchone())[0] == 2  # type: ignore[index]
        for statement in ("UPDATE {s}.manifest_versions SET manifest = '{{}}'", "DELETE FROM {s}.manifest_versions"):
            with pytest.raises(errors.RaiseException, match="append-only"):
                await conn.execute(statement.format(s=SCHEMA))


async def test_setup_adds_version_column_and_archive_table_to_old_db(scratch_db: str) -> None:
    """舊庫（沒有 answers.version、沒有 manifest_versions）跑 setup：補欄、建表、跑兩次不出錯、觸發器仍擋 UPDATE。

    會紅：補欄或建表失敗、第二次 setup 出錯、新表或新欄沒有觸發器。
    """
    from psycopg import AsyncConnection, errors

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(f"DROP TABLE {SCHEMA}.manifest_versions")
        cur = await conn.execute(
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_schema = %s AND table_name = 'answers' AND column_name = 'version'",
            (SCHEMA,),
        )
        assert (await cur.fetchone())[0] == 0  # type: ignore[index]

    for _ in range(2):
        async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2) as store:
            written = await store.add_answer(replace(_new(MEMBER_A), manifest_version="0123456789abcdef"))
            assert (await store.get_answer(written.answer_id)) == written
            await store.save_manifest("demo", "0123456789abcdef", {"id": "demo"})

    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        for statement in (
            "UPDATE {s}.answers SET version = 'changed'",
            "UPDATE {s}.manifest_versions SET version = 'changed'",
        ):
            with pytest.raises(errors.RaiseException, match="append-only"):
                await conn.execute(statement.format(s=SCHEMA))


async def test_old_answers_table_without_setup_drops_version(scratch_db: str) -> None:
    """`setup=False` 且還沒補 version 欄：回答照寫，只是不帶 version。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(replace(_new(MEMBER_A), manifest_version="0123456789abcdef"))
        assert written.manifest_version is None
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {SCHEMA}.answers")
        assert (await cur.fetchone())[0] == 1  # type: ignore[index]


async def test_missing_only_version_keeps_entry_and_timing(scratch_db: str) -> None:
    """已補 entry、timing、還沒補 version 的舊表（setup=False）：只拿掉 version，入口與摘要照寫。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(f"ALTER TABLE {SCHEMA}.answers ADD COLUMN entry text, ADD COLUMN timing jsonb")
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(replace(_new(MEMBER_A, entry="web", timing=TIMING), manifest_version="0123456789abcdef"))
        assert (written.entry, written.timing, written.manifest_version) == ("web", TIMING, None)


async def test_archive_without_table_does_not_fail(scratch_db: str) -> None:
    """setup=False、還沒建 manifest_versions：存回 False、查回 None，不丟例外（啟動不能因此失敗）。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(f"DROP TABLE {SCHEMA}.manifest_versions")
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        assert await store.save_manifest("demo", "0123456789abcdef", {"id": "demo"}) is False
        assert await store.get_manifest("demo", "0123456789abcdef") is None


DECISION = Decision(
    user_id="user-a",
    role="member",
    decided_at=datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=UTC),
    interrupt_id="0123456789abcdef0123456789abcdef",
    action=DecisionAction.CONFIRM,
    edited={"note": "改過的內容"},
    reason="確認過了",
)


async def test_interrupt_ids_and_decision_round_trip(store: PostgresRecordStore) -> None:
    """中斷那筆的 interrupt_ids、續答那筆的 decision 寫進去讀得回；都沒帶時是空與 None。"""
    paused = await store.add_answer(replace(_new(MEMBER_A, outcome="interrupt"), interrupt_ids=(DECISION.interrupt_id,)))
    resumed = await store.add_answer(replace(_new(MEMBER_A), turn_kind=TurnKind.RESUME, decision=DECISION))
    plain = await store.add_answer(_new(MEMBER_A))
    assert (await store.get_answer(paused.answer_id)) == paused
    assert (await store.get_answer(resumed.answer_id)) == resumed
    read = await store.get_answer(plain.answer_id)
    assert read is not None and (read.interrupt_ids, read.decision) == ((), None)
    minimal = replace(DECISION, edited=None, reason=None, action=DecisionAction.CANCEL)
    again = await store.add_answer(replace(_new(MEMBER_A), turn_kind=TurnKind.RESUME, decision=minimal))
    assert (await store.get_answer(again.answer_id)).decision == minimal  # type: ignore[union-attr]


async def test_missing_only_decision_columns_keeps_version(scratch_db: str) -> None:
    """已補到 version、還沒補 interrupt_ids 與 decision 的舊表（setup=False）：只拿掉這兩欄，其餘照寫。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(f"ALTER TABLE {SCHEMA}.answers ADD COLUMN entry text, ADD COLUMN timing jsonb, ADD COLUMN version text")
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(
            replace(_new(MEMBER_A, entry="web"), manifest_version="0123456789abcdef", decision=DECISION)
        )
        assert (written.entry, written.manifest_version, written.decision) == ("web", "0123456789abcdef", None)


async def test_setup_adds_decision_columns_with_triggers(scratch_db: str) -> None:
    """舊庫跑 setup 補上 interrupt_ids、decision，新欄一樣只增不改。"""
    from psycopg import AsyncConnection, errors

    await _create_old_tables(scratch_db)
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2) as store:
        written = await store.add_answer(replace(_new(MEMBER_A), decision=DECISION, interrupt_ids=("x",)))
        assert (await store.get_answer(written.answer_id)) == written
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        for statement in ("UPDATE {s}.answers SET decision = NULL", "UPDATE {s}.answers SET interrupt_ids = NULL"):
            with pytest.raises(errors.RaiseException, match="append-only"):
                await conn.execute(statement.format(s=SCHEMA))


async def test_plain_answer_on_table_without_decision_columns_needs_no_fallback(
    scratch_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """不中斷、不續答的回答不帶這兩欄：只缺這兩欄的舊表上一次就寫進去，不記缺欄位的 warning。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(f"ALTER TABLE {SCHEMA}.answers ADD COLUMN entry text, ADD COLUMN timing jsonb, ADD COLUMN version text")
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(replace(_new(MEMBER_A, entry="web"), manifest_version="0123456789abcdef"))
    assert (written.entry, written.manifest_version) == ("web", "0123456789abcdef")
    assert not [r for r in caplog.records if "缺" in r.getMessage()]


EVIDENCE = (
    {"source": "row:1", "label": "第一筆"},
    {"source": "repo:fake/demo#a.md@0000000", "label": "說明檔", "url": "https://example.test/a", "excerpt": "摘錄"},
)
CLARIFY = {"asked": "要查哪一個？", "candidates": ["甲", "乙"]}


async def test_evidence_and_clarify_round_trip(store: PostgresRecordStore) -> None:
    """依據照順序、追問原樣讀回；沒交是 None，交了空清單讀回空清單。"""
    written = await store.add_answer(replace(_new(MEMBER_A), evidence=EVIDENCE, clarify=CLARIFY))
    assert (await store.get_answer(written.answer_id)) == written
    assert (written.evidence, written.clarify) == (EVIDENCE, CLARIFY)
    plain = await store.get_answer((await store.add_answer(_new(MEMBER_A))).answer_id)
    assert plain is not None and (plain.evidence, plain.clarify) == (None, None)
    empty = await store.get_answer((await store.add_answer(replace(_new(MEMBER_A), evidence=()))).answer_id)
    assert empty is not None and empty.evidence == ()


async def test_setup_adds_evidence_columns_old_rows_null_and_append_only(scratch_db: str) -> None:
    """驗收 3（資料表這端）：加欄位前建的表跑 setup 補上，舊列兩欄是 NULL；新欄一樣只增不改。"""
    from psycopg import AsyncConnection, errors, sql

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(
            sql.SQL(
                "INSERT INTO {}.answers (answer_id, conversation_key, client_thread_id, agent, tenant_id, user_id,"
                " actor_role, graph_version, prompt_version, turn_kind, question, answer, tool_calls, outcome)"
                " VALUES ('old-1', 'demo:tenant-a:user-a:0123456789abcdef', 't', 'demo', 'tenant-a', 'user-a',"
                " 'member', 'g', 'p', 'message', '舊問題', '舊回答', '[]', 'done')"
            ).format(sql.Identifier(SCHEMA))
        )
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2) as store:
        old = await store.get_answer("old-1")
        assert old is not None and (old.evidence, old.clarify) == (None, None)
        written = await store.add_answer(replace(_new(MEMBER_A), evidence=EVIDENCE, clarify=CLARIFY))
        assert (await store.get_answer(written.answer_id)) == written
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        for statement in ("UPDATE {s}.answers SET evidence = NULL", "UPDATE {s}.answers SET clarify = NULL"):
            with pytest.raises(errors.RaiseException, match="append-only"):
                await conn.execute(statement.format(s=SCHEMA))


DETAIL = {"schema": "demo/1", "items": [{"id": "fake-1", "ok": True, "score": 0.5, "note": None}]}


async def test_detail_round_trip(store: PostgresRecordStore) -> None:
    """自訂明細原樣讀回，單筆與清單查詢都帶；沒交是 None，空 object 讀回空 object。"""
    written = await store.add_answer(replace(_new(MEMBER_A), detail=DETAIL))
    assert written.detail == DETAIL
    assert (await store.get_answer(written.answer_id)) == written
    plain = await store.add_answer(_new(MEMBER_A))
    empty = await store.add_answer(replace(_new(MEMBER_A), detail={}))
    listed = await store.answers_of(written.conversation_key)
    assert {a.answer_id: a.detail for a in listed} == {
        written.answer_id: DETAIL,
        plain.answer_id: None,
        empty.answer_id: {},
    }


async def test_setup_adds_detail_to_existing_table(scratch_db: str) -> None:
    """上一版的表（補到 clarify）跑 setup 後可寫可讀，舊列是 None，而且寫入後不能改。"""
    from psycopg import AsyncConnection, errors

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(
            f"ALTER TABLE {SCHEMA}.answers ADD COLUMN entry text, ADD COLUMN timing jsonb, ADD COLUMN version text,"
            " ADD COLUMN interrupt_ids jsonb, ADD COLUMN decision jsonb, ADD COLUMN evidence jsonb, ADD COLUMN clarify jsonb"
        )
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        # 還沒補欄位：只少 detail，依據與追問照寫
        old = await store.add_answer(replace(_new(MEMBER_A), evidence=EVIDENCE, clarify=CLARIFY, detail=DETAIL))
        assert (old.evidence, old.clarify, old.detail) == (EVIDENCE, CLARIFY, None)
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, max_size=2) as store:
        assert (await store.get_answer(old.answer_id)) == old
        written = await store.add_answer(replace(_new(MEMBER_A), detail=DETAIL))
        assert (await store.get_answer(written.answer_id)) == written and written.detail == DETAIL
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        with pytest.raises(errors.RaiseException, match="append-only"):
            await conn.execute(f"UPDATE {SCHEMA}.answers SET detail = NULL")


async def test_missing_only_evidence_columns_keeps_decision(scratch_db: str) -> None:
    """已補到 decision、還沒補依據與追問的舊表（setup=False）：只拿掉這兩欄，其餘照寫。"""
    from psycopg import AsyncConnection

    await _create_old_tables(scratch_db)
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
        await conn.execute(
            f"ALTER TABLE {SCHEMA}.answers ADD COLUMN entry text, ADD COLUMN timing jsonb, ADD COLUMN version text,"
            " ADD COLUMN interrupt_ids jsonb, ADD COLUMN decision jsonb"
        )
    async with open_postgres_record_store(scratch_db, schema=SCHEMA, setup=False, max_size=2) as store:
        written = await store.add_answer(
            replace(_new(MEMBER_A, entry="web"), decision=DECISION, evidence=EVIDENCE, clarify=CLARIFY)
        )
        assert (written.entry, written.decision) == ("web", DECISION)
        assert (written.evidence, written.clarify) == (None, None)
        # 沒交依據與追問的回答不帶這兩欄，一次就寫進去
        plain = await store.add_answer(_new(MEMBER_A))
        assert plain.evidence is None
