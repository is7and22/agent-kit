"""`dev.infra.checkpointer.open_postgres_checkpointer` 的 `schema` 參數。

要 Postgres 的測試讀 `AGENT_KIT_TEST_PG_URL`（指向可建資料庫的帳號），沒設就跳過。
每個測試建一個不重複名字的資料庫，結束時刪掉，不碰既有資料。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from dev.infra.checkpointer import open_postgres_checkpointer

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")
needs_pg = pytest.mark.skipif(not PG_URL, reason="沒設 AGENT_KIT_TEST_PG_URL")

FAKE_URL = "postgresql://fake-user:fake-pw@db.example.org/fake_db"


@pytest.fixture
async def scratch_db() -> AsyncIterator[str]:
    name = f"kit_test_{uuid.uuid4().hex[:12]}"
    async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield make_conninfo(PG_URL, dbname=name)
    finally:
        async with await AsyncConnection.connect(PG_URL, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


async def _schemas_with_table(conninfo: str, table: str) -> set[str]:
    async with await AsyncConnection.connect(conninfo) as conn:
        cur = await conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = %s", (table,)
        )
        return {row[0] for row in await cur.fetchall()}


@needs_pg
async def test_tables_land_in_given_schema(scratch_db: str) -> None:
    schema = f"kit_test_{uuid.uuid4().hex[:8]}"
    async with open_postgres_checkpointer(scratch_db, max_size=4, schema=schema) as cp:
        # 同時借兩條不同的連線：每條都要指向該 schema，不只第一條
        pool = cp.conn
        async with pool.connection() as c1, pool.connection() as c2:  # type: ignore[union-attr]
            for conn in (c1, c2):
                cur = await conn.execute("SELECT current_schema() AS s")
                row = await cur.fetchone()
                assert row is not None
                assert row["s"] == schema
    assert await _schemas_with_table(scratch_db, "checkpoints") == {schema}


@needs_pg
async def test_without_schema_tables_stay_in_public(scratch_db: str) -> None:
    async with open_postgres_checkpointer(scratch_db, max_size=4):
        pass
    assert await _schemas_with_table(scratch_db, "checkpoints") == {"public"}


@needs_pg
async def test_existing_schema_is_reused(scratch_db: str) -> None:
    schema = "kit_test_reuse"
    for _ in range(2):
        async with open_postgres_checkpointer(scratch_db, max_size=4, schema=schema):
            pass
    assert await _schemas_with_table(scratch_db, "checkpoints") == {schema}


@needs_pg
async def test_existing_schema_needs_no_create_privilege(scratch_db: str) -> None:
    """DBA 已建好 schema、agent 帳號沒有資料庫 CREATE 權限：setup=True 仍要能開。"""
    role = f"kit_test_role_{uuid.uuid4().hex[:8]}"
    schema = "kit_test_prebuilt"
    async with await AsyncConnection.connect(scratch_db, autocommit=True) as admin:
        await admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'fake-role-pw'").format(sql.Identifier(role))
        )
        await admin.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(sql.Identifier(schema), sql.Identifier(role))
        )
    try:
        agent_url = make_conninfo(scratch_db, user=role, password="fake-role-pw")
        async with open_postgres_checkpointer(agent_url, max_size=4, schema=schema):
            pass
        assert await _schemas_with_table(scratch_db, "checkpoints") == {schema}
    finally:
        async with await AsyncConnection.connect(scratch_db, autocommit=True) as admin:
            await admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            await admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("bad", ["", "1abc", "Abc", "a-b", "a b", 'x"; DROP SCHEMA public; --', "ä"])
async def test_invalid_schema_name_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match=r"\[a-z_\]\[a-z0-9_\]\*"):
        async with open_postgres_checkpointer(FAKE_URL, schema=bad):
            pass


@pytest.mark.parametrize(
    "conninfo",
    [
        make_conninfo(FAKE_URL, options="-c search_path=other"),
        "postgresql://fake-user:fake-pw@db.example.org/fake_db?options=-c%20search_path%3Dother",
        "postgresql+asyncpg://fake-user:fake-pw@db.example.org/fake_db?options=-csearch_path%3Dother",
        make_conninfo(FAKE_URL, options="-c SEARCH_PATH=other"),
    ],
)
async def test_search_path_in_conninfo_and_schema_conflict(conninfo: str) -> None:
    with pytest.raises(ValueError, match="search_path"):
        async with open_postgres_checkpointer(conninfo, schema="kit"):
            pass


def test_other_options_are_kept() -> None:
    from dev.infra.checkpointer import _with_search_path

    out = conninfo_to_dict(_with_search_path(make_conninfo(FAKE_URL, options="-c statement_timeout=5000"), "kit"))
    assert out["options"] == "-c statement_timeout=5000 -c search_path=kit"
    assert out["dbname"] == "fake_db"
