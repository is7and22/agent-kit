"""要 Postgres 的測試讀 `AGENT_KIT_TEST_PG_URL`（指向可建資料庫的帳號），沒設就跳過。

每個測試建一個不重複名字的資料庫，結束時刪掉，不碰既有資料。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import pytest

PG_URL = os.environ.get("AGENT_KIT_TEST_PG_URL", "")


@pytest.fixture
async def scratch_db() -> AsyncIterator[str]:
    if not PG_URL:
        pytest.skip("沒設 AGENT_KIT_TEST_PG_URL")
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
