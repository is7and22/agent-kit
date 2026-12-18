"""`RecordStore` 的 Postgres 實作。選用安裝 `dev-record[postgres]`。

    async with open_postgres_record_store(settings.database_url, schema="agent_record") as store:
        app.state.record_store = store
        yield

連線字串與 schema 都由組裝根給，本模組不讀環境變數。需要 Postgres 14 以上
（`CREATE OR REPLACE TRIGGER`）。

## 只增不改靠資料庫擋

每張表掛 `BEFORE UPDATE OR DELETE`（逐列）與 `BEFORE TRUNCATE`（逐句）觸發器，一律丟
例外。只寫在文件裡的話，哪天有人為了修一筆資料下 UPDATE，就再也說不出原本是什麼。

觸發器擋得住程式與手動 SQL，擋不住表的擁有者把觸發器拿掉或 `DROP TABLE`。正式環境
要讓 agent 用的帳號只有 `INSERT`、`SELECT`，建表與 migration 用另一個帳號
（`setup=False`）。
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from psycopg import errors, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from dev.record.model import (
    REVIEW_KINDS,
    SOURCE_OF_KIND,
    AccessRecord,
    Actor,
    Answer,
    AnswerPage,
    Decision,
    CaseRevision,
    CaseStatus,
    ConversationKey,
    ConversationSummary,
    NewAnswer,
    ReviewItem,
    Signal,
    SignalKind,
    SignalSource,
    TurnKind,
    TurnTiming,
    check_signal,
)
from dev.record.store import CaseConflict

logger = logging.getLogger(__name__)

_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_DRIVER_PREFIXES = ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://")

TABLES = ("answers", "signals", "eval_cases", "access_log", "manifest_versions")

_DDL = """
CREATE TABLE IF NOT EXISTS {s}.answers (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    answer_id text PRIMARY KEY,
    conversation_key text NOT NULL,
    client_thread_id text NOT NULL,
    agent text NOT NULL,
    tenant_id text NOT NULL,
    user_id text NOT NULL,
    actor_role text NOT NULL CHECK (actor_role <> ''),
    graph_version text NOT NULL CHECK (graph_version <> ''),
    prompt_version text NOT NULL CHECK (prompt_version <> ''),
    trace_id text,
    turn_kind text NOT NULL CHECK (turn_kind IN ('message', 'tool_results', 'resume', 'agent_initiated')),
    question text NOT NULL,
    answer text NOT NULL,
    tool_calls jsonb NOT NULL,
    outcome text NOT NULL,
    created_at timestamptz(3) NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS answers_by_user ON {s}.answers (user_id, agent, seq);
CREATE INDEX IF NOT EXISTS answers_by_conversation ON {s}.answers (conversation_key, seq);

CREATE TABLE IF NOT EXISTS {s}.signals (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    signal_id text PRIMARY KEY,
    answer_id text NOT NULL REFERENCES {s}.answers (answer_id),
    kind text NOT NULL CHECK (kind IN ('thumbs_down', 'regenerate', 'system')),
    subtype text,
    source text NOT NULL CHECK (source IN ('user', 'system')),
    actor_id text NOT NULL CHECK (actor_id <> ''),
    actor_role text NOT NULL CHECK (actor_role <> ''),
    note text,
    created_at timestamptz(3) NOT NULL DEFAULT clock_timestamp(),
    CHECK ((kind = 'system') = (subtype IS NOT NULL)),
    CHECK ((kind = 'system') = (source = 'system'))
);
CREATE INDEX IF NOT EXISTS signals_by_answer ON {s}.signals (answer_id, seq);

CREATE TABLE IF NOT EXISTS {s}.eval_cases (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    revision_id text PRIMARY KEY,
    case_id text NOT NULL,
    answer_id text NOT NULL REFERENCES {s}.answers (answer_id),
    status text NOT NULL CHECK (status IN ('pending', 'accepted', 'rejected')),
    expected_output jsonb NOT NULL,
    reference_answer text,
    actor_id text NOT NULL CHECK (actor_id <> ''),
    actor_role text NOT NULL CHECK (actor_role <> ''),
    supersedes text UNIQUE REFERENCES {s}.eval_cases (revision_id),
    created_at timestamptz(3) NOT NULL DEFAULT clock_timestamp()
);
-- 一個案例只有一個起點、一筆回答只有一個案例；supersedes UNIQUE 讓版本鏈不分岔
CREATE UNIQUE INDEX IF NOT EXISTS eval_cases_one_root ON {s}.eval_cases (case_id) WHERE supersedes IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS eval_cases_one_per_answer ON {s}.eval_cases (answer_id) WHERE supersedes IS NULL;
CREATE INDEX IF NOT EXISTS eval_cases_by_case ON {s}.eval_cases (case_id, seq);

CREATE TABLE IF NOT EXISTS {s}.access_log (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    access_id text PRIMARY KEY,
    viewer_id text NOT NULL CHECK (viewer_id <> ''),
    viewer_role text NOT NULL CHECK (viewer_role <> ''),
    conversation_key text NOT NULL,
    reason text,
    created_at timestamptz(3) NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS access_log_by_conversation ON {s}.access_log (conversation_key, seq);

-- agent 宣告（dev.manifest）依版本存檔：同一個 agent 的同一個版本只存一份，回答的 version 欄指到這裡
CREATE TABLE IF NOT EXISTS {s}.manifest_versions (
    seq bigint GENERATED ALWAYS AS IDENTITY,
    agent text NOT NULL CHECK (agent <> ''),
    version text NOT NULL CHECK (version <> ''),
    manifest jsonb NOT NULL,
    created_at timestamptz(3) NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (agent, version)
);

CREATE OR REPLACE FUNCTION {s}.reject_record_change() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'append-only: % on %.% rejected', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
END
$fn$;
"""

# 後來加的欄位：舊表也要補上，所以不寫進 CREATE TABLE。加欄位不觸發 UPDATE 觸發器，舊列的新欄位是 NULL。
# ALTER TABLE 就算 IF NOT EXISTS 也會先拿 ACCESS EXCLUSIVE 鎖、排在長查詢後面卡住所有讀寫，所以先查缺哪些才補
_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("answers", "entry", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS entry text"),
    ("answers", "timing", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS timing jsonb"),
    ("answers", "version", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS version text"),
    ("answers", "interrupt_ids", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS interrupt_ids jsonb"),
    ("answers", "decision", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS decision jsonb"),
    ("answers", "evidence", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS evidence jsonb"),
    ("answers", "clarify", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS clarify jsonb"),
    ("answers", "detail", "ALTER TABLE {s}.answers ADD COLUMN IF NOT EXISTS detail jsonb"),
    (
        "access_log",
        "answer_id",
        "ALTER TABLE {s}.access_log ADD COLUMN IF NOT EXISTS answer_id text REFERENCES {s}.answers (answer_id)",
    ),
)
# 第一次在大表上建索引會擋寫入；表已經很大時，由 migration 先用 CREATE INDEX CONCURRENTLY 建好同名索引
_ADDED_INDEXES = """
CREATE INDEX IF NOT EXISTS answers_by_agent ON {s}.answers (agent, seq);
CREATE INDEX IF NOT EXISTS access_log_by_answer ON {s}.access_log (answer_id, seq) WHERE answer_id IS NOT NULL;
"""

_TRIGGERS = """
CREATE OR REPLACE TRIGGER {row_trigger} BEFORE UPDATE OR DELETE ON {s}.{table}
    FOR EACH ROW EXECUTE FUNCTION {s}.reject_record_change();
CREATE OR REPLACE TRIGGER {truncate_trigger} BEFORE TRUNCATE ON {s}.{table}
    FOR EACH STATEMENT EXECUTE FUNCTION {s}.reject_record_change();
"""


def to_psycopg_conninfo(url: str) -> str:
    """`postgresql+asyncpg://...` 這類 SQLAlchemy URL 換成 psycopg 認得的 `postgresql://...`。"""
    for prefix in _DRIVER_PREFIXES:
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


def _new_id() -> str:
    return uuid.uuid4().hex


class PostgresRecordStore:
    """`RecordStore` 的 Postgres 實作。連線池由呼叫端給，或用 `open_postgres_record_store` 開。

    連線池要開 `autocommit=True`、`row_factory=dict_row`。
    """

    def __init__(self, pool: AsyncConnectionPool[Any], *, schema: str) -> None:
        if not _SCHEMA_NAME.fullmatch(schema):
            raise ValueError(f"schema 只收小寫英文、數字、底線，且不以數字開頭（[a-z_][a-z0-9_]*）：{schema!r}")
        self._pool = pool
        self._schema = schema
        self._s = sql.Identifier(schema)

    def _q(self, text: str, **identifiers: str) -> sql.Composed:
        ids = {k: sql.Identifier(v) for k, v in identifiers.items()}
        return sql.SQL(text).format(s=self._s, **ids)  # type: ignore[arg-type]  # SQL 字串是本模組的常數

    async def setup(self) -> None:
        """建 schema、表、索引與只增不改的觸發器。冪等。"""
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (self._schema,))
            # 先查再建：schema 已由 DBA 建好、帳號沒有資料庫 CREATE 權限時，IF NOT EXISTS 也會失敗
            if await cur.fetchone() is None:
                await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(self._s))
            async with conn.transaction():
                # 多個副本同時啟動時，CREATE ... IF NOT EXISTS 會互撞（pg_type 唯一鍵）；同一個 schema 排隊建
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"dev_record_setup:{self._schema}",))
                await conn.execute(self._q(_DDL))
                cur = await conn.execute(
                    "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s",
                    (self._schema,),
                )
                existing = {(r["table_name"], r["column_name"]) for r in await cur.fetchall()}
                for table, column, alter in _ADDED_COLUMNS:
                    if (table, column) not in existing:
                        await conn.execute(self._q(alter))
                await conn.execute(self._q(_ADDED_INDEXES))
                for table in TABLES:
                    await conn.execute(
                        self._q(
                            _TRIGGERS,
                            table=table,
                            row_trigger=f"{table}_append_only",
                            truncate_trigger=f"{table}_no_truncate",
                        )
                    )

    # ── 寫入 ──────────────────────────────────────────────────────
    async def add_answer(self, new: NewAnswer) -> Answer:
        key = new.key
        params = {
            "answer_id": _new_id(),
            "conversation_key": new.conversation_key,
            "client_thread_id": new.client_thread_id,
            "agent": key.agent,
            "tenant_id": key.tenant_id,
            "user_id": key.user_id,
            "actor_role": new.actor.role,
            "graph_version": new.version.graph,
            "prompt_version": new.version.prompt,
            "trace_id": new.trace_id,
            "turn_kind": new.turn_kind.value,
            "question": new.question,
            "answer": new.answer,
            "tool_calls": Jsonb(list(new.tool_calls)),
            "outcome": new.outcome,
            "entry": new.entry,
            "timing": Jsonb(new.timing.to_dict()) if new.timing is not None else None,
            "version": new.manifest_version,
        }
        # 沒值就不放進 INSERT（資料庫預設 NULL）：一般回答在還沒補這幾欄的舊表上不必撞一次缺欄位
        if new.interrupt_ids:
            params["interrupt_ids"] = Jsonb(list(new.interrupt_ids))
        if new.decision is not None:
            params["decision"] = Jsonb(new.decision.to_dict())
        if new.evidence is not None:
            params["evidence"] = Jsonb(list(new.evidence))
        if new.clarify is not None:
            params["clarify"] = Jsonb(new.clarify)
        if new.detail is not None:
            params["detail"] = Jsonb(new.detail)
        async with self._pool.connection() as conn:
            # `setup=False` 的部署先升了 kit、migration 還沒補欄位：一次拿掉一批後補的欄位重試，
            # 先只拿掉最新的一批，已經補好的照寫。紀錄不能因缺欄位斷掉
            columns = list(params)
            for missing in (
                ("detail",),
                ("evidence", "clarify"),
                ("interrupt_ids", "decision"),
                ("version",),
                ("entry", "timing"),
            ):
                try:
                    cur = await conn.execute(self._insert_answer(columns), params)
                    break
                except errors.UndefinedColumn:
                    logger.warning("answers 表缺 %s 欄位，這筆不寫它們；請跑 setup() 補欄位", "、".join(missing))
                    columns = [c for c in columns if c not in missing]
            else:
                cur = await conn.execute(self._insert_answer(columns), params)
            return _answer(await _one(cur))

    def _insert_answer(self, columns: list[str]) -> sql.Composed:
        return sql.SQL("INSERT INTO {s}.answers ({cols}) VALUES ({vals}) RETURNING *").format(
            s=self._s,
            cols=sql.SQL(", ").join(map(sql.Identifier, columns)),
            vals=sql.SQL(", ").join(sql.Placeholder(c) for c in columns),
        )

    async def add_signal(
        self,
        answer_id: str,
        kind: SignalKind,
        actor: Actor,
        *,
        subtype: str | None = None,
        note: str | None = None,
    ) -> Signal:
        kind = SignalKind(kind)
        check_signal(kind, subtype, note)
        async with self._pool.connection() as conn:
            try:
                cur = await conn.execute(
                    self._q(
                        "INSERT INTO {s}.signals (signal_id, answer_id, kind, subtype, source, actor_id, actor_role, note)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *"
                    ),
                    (
                        _new_id(),
                        answer_id,
                        kind.value,
                        subtype,
                        SOURCE_OF_KIND[kind].value,
                        actor.user_id,
                        actor.role,
                        note,
                    ),
                )
            except errors.ForeignKeyViolation as e:
                raise LookupError(f"回答不存在：{answer_id!r}") from e
            return _signal(await _one(cur))

    async def create_case(
        self,
        answer_id: str,
        expected_output: dict[str, Any],
        actor: Actor,
        *,
        reference_answer: str | None = None,
        status: CaseStatus = CaseStatus.PENDING,
    ) -> CaseRevision:
        if not isinstance(expected_output, dict):
            raise TypeError("expected_output 要是 dict（dev.eval 的案例格式）")
        async with self._pool.connection() as conn:
            try:
                cur = await conn.execute(
                    self._q(
                        "INSERT INTO {s}.eval_cases"
                        " (revision_id, case_id, answer_id, status, expected_output, reference_answer, actor_id, actor_role)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *"
                    ),
                    (
                        _new_id(),
                        _new_id(),
                        answer_id,
                        CaseStatus(status).value,
                        Jsonb(expected_output),
                        reference_answer,
                        actor.user_id,
                        actor.role,
                    ),
                )
            except errors.ForeignKeyViolation as e:
                raise LookupError(f"回答不存在：{answer_id!r}") from e
            except errors.UniqueViolation as e:
                raise CaseConflict(f"這筆回答已經有評估案例：{answer_id!r}") from e
            return _case(await _one(cur))

    async def set_case_status(self, case_id: str, status: CaseStatus, actor: Actor) -> CaseRevision:
        status = CaseStatus(status)
        try:
            async with self._pool.connection() as conn, conn.transaction():
                cur = await conn.execute(
                    self._q(
                        "SELECT * FROM {s}.eval_cases r WHERE r.case_id = %s"
                        " AND NOT EXISTS (SELECT 1 FROM {s}.eval_cases n WHERE n.supersedes = r.revision_id)"
                    ),
                    (case_id,),
                )
                rows = await cur.fetchall()
                if not rows:
                    raise LookupError(f"評估案例不存在：{case_id!r}")
                current = _case(rows[0])
                if current.status is status:
                    raise ValueError(f"案例 {case_id!r} 已經是 {status.value}")
                cur = await conn.execute(
                    self._q(
                        "INSERT INTO {s}.eval_cases"
                        " (revision_id, case_id, answer_id, status, expected_output, reference_answer,"
                        "  actor_id, actor_role, supersedes)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *"
                    ),
                    (
                        _new_id(),
                        current.case_id,
                        current.answer_id,
                        status.value,
                        Jsonb(current.expected_output),
                        current.reference_answer,
                        actor.user_id,
                        actor.role,
                        current.revision_id,
                    ),
                )
                return _case(await _one(cur))
        except errors.UniqueViolation as e:
            raise CaseConflict(f"案例 {case_id!r} 同時被改，這筆依據的版本已不是最新") from e

    async def record_access(self, viewer: Actor, conversation_key: str, *, reason: str | None = None) -> AccessRecord:
        ConversationKey.check_shape(conversation_key)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                self._q(
                    "INSERT INTO {s}.access_log (access_id, viewer_id, viewer_role, conversation_key, reason)"
                    " VALUES (%s, %s, %s, %s, %s) RETURNING *"
                ),
                (_new_id(), viewer.user_id, viewer.role, conversation_key, reason),
            )
            return _access(await _one(cur))

    async def record_answer_access(
        self, viewer: Actor, answer_id: str, *, reason: str | None = None
    ) -> AccessRecord:
        async with self._pool.connection() as conn:
            # 對話鍵從回答取，同一句寫入：查與寫之間不會有別的狀態
            cur = await conn.execute(
                self._q(
                    "INSERT INTO {s}.access_log (access_id, viewer_id, viewer_role, conversation_key, reason, answer_id)"
                    " SELECT %s, %s, %s, a.conversation_key, %s, a.answer_id FROM {s}.answers a WHERE a.answer_id = %s"
                    " RETURNING *"
                ),
                (_new_id(), viewer.user_id, viewer.role, reason, answer_id),
            )
            row = await cur.fetchone()
            if row is None:
                raise LookupError(f"回答不存在：{answer_id!r}")
            return _access(row)

    # ── 查詢 ──────────────────────────────────────────────────────
    async def get_answer(self, answer_id: str) -> Answer | None:
        rows = await self._fetch("SELECT * FROM {s}.answers WHERE answer_id = %s", (answer_id,))
        return _answer(rows[0]) if rows else None

    async def signals_of(self, answer_id: str) -> list[Signal]:
        rows = await self._fetch("SELECT * FROM {s}.signals WHERE answer_id = %s ORDER BY seq", (answer_id,))
        return [_signal(r) for r in rows]

    async def conversations(
        self,
        user_id: str,
        *,
        agent: str | None = None,
        tenant_id: str | None = None,
        limit: int = 50,
    ) -> list[ConversationSummary]:
        rows = await self._fetch(
            "SELECT conversation_key, min(client_thread_id) AS client_thread_id, min(agent) AS agent,"
            " coalesce((array_agg(question ORDER BY seq) FILTER (WHERE question <> ''))[1], '') AS first_question,"
            " count(*) AS answer_count, min(created_at) AS started_at, max(created_at) AS last_at, max(seq) AS last_seq"
            " FROM {s}.answers"
            " WHERE user_id = %(user_id)s"
            " AND (%(agent)s::text IS NULL OR agent = %(agent)s)"
            " AND (%(tenant)s::text IS NULL OR tenant_id = %(tenant)s)"
            " GROUP BY conversation_key ORDER BY last_seq DESC LIMIT %(limit)s",
            {"user_id": user_id, "agent": agent, "tenant": tenant_id, "limit": limit},
        )
        return [
            ConversationSummary(
                conversation_key=r["conversation_key"],
                client_thread_id=r["client_thread_id"],
                agent=r["agent"],
                first_question=r["first_question"],
                answer_count=int(r["answer_count"]),
                started_at=r["started_at"],
                last_at=r["last_at"],
            )
            for r in rows
        ]

    async def answers_of(self, conversation_key: str) -> list[Answer]:
        rows = await self._fetch(
            "SELECT * FROM {s}.answers WHERE conversation_key = %s ORDER BY seq", (conversation_key,)
        )
        return [_answer(r) for r in rows]

    async def review_queue(self, *, agent: str | None = None, limit: int = 100) -> list[ReviewItem]:
        kinds = sorted(k.value for k in REVIEW_KINDS)
        rows = await self._fetch(
            "SELECT a.* FROM {s}.answers a"
            " WHERE EXISTS (SELECT 1 FROM {s}.signals g WHERE g.answer_id = a.answer_id AND g.kind = ANY(%(kinds)s))"
            " AND NOT EXISTS (SELECT 1 FROM {s}.eval_cases c WHERE c.answer_id = a.answer_id)"
            " AND (%(agent)s::text IS NULL OR a.agent = %(agent)s)"
            " ORDER BY a.seq DESC LIMIT %(limit)s",
            {"kinds": kinds, "agent": agent, "limit": limit},
        )
        answers = [_answer(r) for r in rows]
        if not answers:
            return []
        signal_rows = await self._fetch(
            "SELECT * FROM {s}.signals WHERE answer_id = ANY(%s) ORDER BY seq",
            ([a.answer_id for a in answers],),
        )
        by_answer: dict[str, list[Signal]] = {}
        for r in signal_rows:
            by_answer.setdefault(r["answer_id"], []).append(_signal(r))
        return [ReviewItem(answer=a, signals=tuple(by_answer.get(a.answer_id, []))) for a in answers]

    async def case_history(self, case_id: str) -> list[CaseRevision]:
        rows = await self._fetch("SELECT * FROM {s}.eval_cases WHERE case_id = %s ORDER BY seq", (case_id,))
        return [_case(r) for r in rows]

    async def current_cases(
        self, *, agent: str | None = None, status: CaseStatus | None = None
    ) -> list[CaseRevision]:
        rows = await self._fetch(
            "SELECT r.* FROM {s}.eval_cases r JOIN {s}.answers a ON a.answer_id = r.answer_id"
            " WHERE NOT EXISTS (SELECT 1 FROM {s}.eval_cases n WHERE n.supersedes = r.revision_id)"
            " AND (%(agent)s::text IS NULL OR a.agent = %(agent)s)"
            " AND (%(status)s::text IS NULL OR r.status = %(status)s)"
            " ORDER BY r.seq",
            {"agent": agent, "status": CaseStatus(status).value if status is not None else None},
        )
        return [_case(r) for r in rows]

    async def accepted_cases(self, *, agent: str | None = None) -> list[dict[str, Any]]:
        rows = await self._fetch(
            "SELECT r.case_id, r.revision_id, r.answer_id, r.expected_output, r.reference_answer,"
            " r.actor_id AS confirmed_by, r.actor_role AS confirmed_role, r.created_at AS confirmed_at,"
            " a.agent, a.question, a.answer, a.trace_id, a.graph_version, a.prompt_version"
            " FROM {s}.eval_cases r JOIN {s}.answers a ON a.answer_id = r.answer_id"
            " WHERE r.status = 'accepted'"
            " AND NOT EXISTS (SELECT 1 FROM {s}.eval_cases n WHERE n.supersedes = r.revision_id)"
            " AND (%(agent)s::text IS NULL OR a.agent = %(agent)s)"
            " ORDER BY r.seq",
            {"agent": agent},
        )
        return [{**r, "confirmed_at": r["confirmed_at"].isoformat()} for r in rows]

    async def accesses_of(self, conversation_key: str) -> list[AccessRecord]:
        rows = await self._fetch(
            "SELECT * FROM {s}.access_log WHERE conversation_key = %s ORDER BY seq", (conversation_key,)
        )
        return [_access(r) for r in rows]

    async def accesses_of_answer(self, answer_id: str) -> list[AccessRecord]:
        rows = await self._fetch("SELECT * FROM {s}.access_log WHERE answer_id = %s ORDER BY seq", (answer_id,))
        return [_access(r) for r in rows]

    async def answers_of_agent(
        self,
        agent: str,
        *,
        tenant_ids: Collection[str] | None = None,
        entries: Collection[str] | None = None,
        exclude_entries: Collection[str] | None = None,
        outcomes: Collection[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> AnswerPage:
        before = _parse_cursor(cursor)
        limit = max(1, min(int(limit), 500))
        rows = await self._fetch(
            "SELECT * FROM {s}.answers WHERE agent = %(agent)s"
            " AND (%(tenants)s::text[] IS NULL OR tenant_id = ANY(%(tenants)s))"
            " AND (%(entries)s::text[] IS NULL OR entry = ANY(%(entries)s))"
            # NOT IN 遇到 NULL 會整列消失；沒有入口的回答不屬於被排除的入口，要留著
            " AND (%(excluded)s::text[] IS NULL OR entry IS NULL OR NOT (entry = ANY(%(excluded)s)))"
            " AND (%(outcomes)s::text[] IS NULL OR outcome = ANY(%(outcomes)s))"
            " AND (%(since)s::timestamptz IS NULL OR created_at >= %(since)s)"
            " AND (%(until)s::timestamptz IS NULL OR created_at < %(until)s)"
            " AND (%(before)s::bigint IS NULL OR seq < %(before)s)"
            " ORDER BY seq DESC LIMIT %(limit)s",
            {
                "agent": agent,
                "tenants": _text_list(tenant_ids),
                "entries": _text_list(entries),
                "excluded": _text_list(exclude_entries),
                "outcomes": _text_list(outcomes),
                "since": since,
                "until": until,
                "before": before,
                "limit": limit + 1,  # 多取一筆判斷有沒有下一頁
            },
        )
        page = rows[:limit]
        next_cursor = str(page[-1]["seq"]) if len(rows) > limit else None
        return AnswerPage(answers=tuple(_answer(r) for r in page), next_cursor=next_cursor)

    # ── agent 宣告依版本存檔（`dev.manifest.ManifestArchive` 的形狀）────────
    async def save_manifest(self, agent: str, version: str, manifest: dict[str, Any]) -> bool:
        """存一份 agent 宣告；這個 agent 的這個版本已經存過就不動，回 `False`。

        `setup=False` 且還沒建 `manifest_versions` 表時記 warning、回 `False`：啟動不能因此失敗。
        """
        async with self._pool.connection() as conn:
            try:
                cur = await conn.execute(
                    self._q(
                        "INSERT INTO {s}.manifest_versions (agent, version, manifest) VALUES (%s, %s, %s)"
                        " ON CONFLICT (agent, version) DO NOTHING RETURNING seq"
                    ),
                    (agent, version, Jsonb(manifest)),
                )
            except errors.UndefinedTable:
                logger.warning("還沒有 manifest_versions 表，這一版沒存；請跑 setup() 建表")
                return False
            return await cur.fetchone() is not None

    async def get_manifest(self, agent: str, version: str) -> dict[str, Any] | None:
        """取某一版；沒有這一版，或還沒建 `manifest_versions` 表，回 `None`。"""
        try:
            rows = await self._fetch(
                "SELECT manifest FROM {s}.manifest_versions WHERE agent = %s AND version = %s", (agent, version)
            )
        except errors.UndefinedTable:
            logger.warning("還沒有 manifest_versions 表，查不到舊版；請跑 setup() 建表")
            return None
        return dict(rows[0]["manifest"]) if rows else None

    async def _fetch(self, text: str, params: Any) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(self._q(text), params)
            return list(await cur.fetchall())


@asynccontextmanager
async def open_postgres_record_store(
    conninfo: str,
    *,
    schema: str,
    setup: bool = True,
    max_size: int = 5,
) -> AsyncIterator[PostgresRecordStore]:
    """開連線池、建 `PostgresRecordStore`，離開時關池。

    `schema` 必填：紀錄表跟 checkpointer 與業務表分開放。`setup=True` 建表（冪等）；
    由部署流程負責 migration 的環境傳 `False`。
    """
    if not conninfo:
        raise ValueError("conninfo 不可為空")
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo=to_psycopg_conninfo(conninfo),
        min_size=1,
        max_size=max_size,
        kwargs={"autocommit": True, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    await pool.open()
    async with pool:
        store = PostgresRecordStore(pool, schema=schema)
        if setup:
            await store.setup()
        yield store


async def _one(cur: Any) -> Mapping[str, Any]:
    row = await cur.fetchone()
    if row is None:  # RETURNING 一定有一列；沒有代表連線池沒開 dict_row 或被觸發器吃掉
        raise RuntimeError("INSERT ... RETURNING 沒有回傳列")
    return row  # type: ignore[no-any-return]


def _text_list(values: Collection[str] | None) -> list[str] | None:
    return None if values is None else [str(v) for v in values]


def _parse_cursor(cursor: str | None) -> int | None:
    if cursor is None or cursor == "":
        return None
    if not cursor.isdigit():
        raise ValueError(f"認不得的游標：{cursor!r}")
    return int(cursor)


def _answer(r: Mapping[str, Any]) -> Answer:
    return Answer(
        answer_id=r["answer_id"],
        conversation_key=r["conversation_key"],
        client_thread_id=r["client_thread_id"],
        agent=r["agent"],
        tenant_id=r["tenant_id"],
        user_id=r["user_id"],
        actor_role=r["actor_role"],
        graph_version=r["graph_version"],
        prompt_version=r["prompt_version"],
        trace_id=r["trace_id"],
        turn_kind=TurnKind(r["turn_kind"]),
        question=r["question"],
        answer=r["answer"],
        tool_calls=tuple(r["tool_calls"] or ()),
        outcome=r["outcome"],
        created_at=r["created_at"],
        entry=r.get("entry"),
        timing=TurnTiming.from_dict(r["timing"]) if r.get("timing") else None,
        manifest_version=r.get("version"),
        interrupt_ids=tuple(r.get("interrupt_ids") or ()),
        decision=Decision.from_dict(r["decision"]) if r.get("decision") else None,
        evidence=tuple(r["evidence"]) if r.get("evidence") is not None else None,
        clarify=r.get("clarify"),
        detail=r.get("detail"),
    )


def _signal(r: Mapping[str, Any]) -> Signal:
    return Signal(
        signal_id=r["signal_id"],
        answer_id=r["answer_id"],
        kind=SignalKind(r["kind"]),
        subtype=r["subtype"],
        source=SignalSource(r["source"]),
        actor_id=r["actor_id"],
        actor_role=r["actor_role"],
        note=r["note"],
        created_at=r["created_at"],
    )


def _case(r: Mapping[str, Any]) -> CaseRevision:
    return CaseRevision(
        revision_id=r["revision_id"],
        case_id=r["case_id"],
        answer_id=r["answer_id"],
        status=CaseStatus(r["status"]),
        expected_output=dict(r["expected_output"]),
        reference_answer=r["reference_answer"],
        actor_id=r["actor_id"],
        actor_role=r["actor_role"],
        supersedes=r["supersedes"],
        created_at=r["created_at"],
    )


def _access(r: Mapping[str, Any]) -> AccessRecord:
    return AccessRecord(
        access_id=r["access_id"],
        viewer_id=r["viewer_id"],
        viewer_role=r["viewer_role"],
        conversation_key=r["conversation_key"],
        reason=r["reason"],
        created_at=r["created_at"],
        answer_id=r.get("answer_id"),
    )


__all__ = ["TABLES", "PostgresRecordStore", "open_postgres_record_store", "to_psycopg_conninfo"]
