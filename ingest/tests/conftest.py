"""讓假資料模組（`ingest_fakes`）可以用模組名 import；Postgres 測試的臨時資料庫。

要 Postgres（含 pgvector 擴充）的測試讀 `AGENT_KIT_TEST_PG_URL`，沒設就跳過。
"""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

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
