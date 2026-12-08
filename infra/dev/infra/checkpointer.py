"""建 LangGraph 的 Postgres checkpointer。

連線字串由呼叫端給，本模組不讀環境變數、不留模組級全域：拿到的 checkpointer
由組裝根交給 `IntentRouter(checkpointer=...)` 與 `build_copilot_router(get_checkpointer=...)`。

    async with open_postgres_checkpointer(settings.database_url) as cp:
        app.state.checkpointer = cp
        yield
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from loguru import logger
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

# SQLAlchemy 風格的 driver 前綴；psycopg 只認 postgresql://
_DRIVER_PREFIXES = ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://")

_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_SEARCH_PATH_OPT = re.compile(r"search_path\s*=", re.IGNORECASE)


def to_psycopg_conninfo(url: str) -> str:
    """把 `postgresql+asyncpg://...` 這類 SQLAlchemy URL 換成 psycopg 認得的 `postgresql://...`。"""
    for prefix in _DRIVER_PREFIXES:
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


def _with_search_path(conninfo: str, schema: str) -> str:
    """驗 schema 名稱，回傳每條連線都把 search_path 設成它的 conninfo。

    寫進 conninfo 的 `options`，連線池之後換上的新連線也會帶到；只在第一條連線
    `SET` 的話，換連線後表會默默落回 public。
    """
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError(f"schema 只收小寫英文、數字、底線，且不以數字開頭（[a-z_][a-z0-9_]*）：{schema!r}")
    options = str(conninfo_to_dict(conninfo).get("options") or "")
    # 設定名稱不分大小寫：-c SEARCH_PATH=x 也算
    if _SEARCH_PATH_OPT.search(options):
        raise ValueError("conninfo 的 options 已設 search_path，又給了 schema；兩者擇一")
    return make_conninfo(conninfo, options=f"{options} -c search_path={schema}".strip())


async def _create_schema(conninfo: str, schema: str) -> None:
    """schema 不存在才建。

    先查再建：Postgres 對 `CREATE SCHEMA IF NOT EXISTS` 先驗資料庫的 CREATE 權限，
    schema 已由 DBA 建好、帳號沒有該權限時也會失敗。
    """
    async with await AsyncConnection.connect(conninfo, autocommit=True) as conn:
        cur = await conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        if await cur.fetchone() is not None:
            return
        await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))


@asynccontextmanager
async def open_postgres_checkpointer(
    conninfo: str,
    *,
    max_size: int = 10,
    setup: bool = True,
    schema: str | None = None,
) -> AsyncIterator[AsyncPostgresSaver]:
    """開連線池、建 `AsyncPostgresSaver`，離開時關池。

    用連線池而不是 `from_conn_string` 的單一長連線：單連線沒有重連與健康檢查，
    資料庫重啟或網路斷一次就永久壞掉，之後每一輪對話都失敗。
    `check=check_connection` 讓每次借出連線前先探活，壞掉就丟棄重建。

    `setup=True` 會建 checkpointer 自己的表（冪等）。由部署流程負責 migration 的
    環境傳 `False`。

    `schema` 給了時，表放在那個 schema：連線池每條連線的 search_path 指向它，
    `setup=True` 時先 `CREATE SCHEMA IF NOT EXISTS`。名稱只收 `[a-z_][a-z0-9_]*`；
    conninfo 已在 `options` 設 search_path 又給 `schema` 會 `ValueError`。
    `setup=False` 不建 schema，由負責 migration 的流程建。
    """
    if not conninfo:
        raise ValueError("conninfo 不可為空")
    conninfo = to_psycopg_conninfo(conninfo)
    if schema is not None:
        conninfo = _with_search_path(conninfo, schema)
        if setup:
            await _create_schema(conninfo, schema)
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo=conninfo,
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    await pool.open()
    async with pool:
        cp = AsyncPostgresSaver(pool)  # type: ignore[arg-type]  # 官方用法接受連線池，型別只宣告單一連線
        if setup:
            await cp.setup()
        logger.info("[Checkpointer] AsyncPostgresSaver ready")
        yield cp
