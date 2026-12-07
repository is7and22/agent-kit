"""建 LangGraph 的 Postgres checkpointer。

連線字串由呼叫端給，本模組不讀環境變數、不留模組級全域：拿到的 checkpointer
由組裝根交給 `IntentRouter(checkpointer=...)` 與 `build_copilot_router(get_checkpointer=...)`。

    async with open_postgres_checkpointer(settings.database_url) as cp:
        app.state.checkpointer = cp
        yield
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from loguru import logger
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

# SQLAlchemy 風格的 driver 前綴；psycopg 只認 postgresql://
_DRIVER_PREFIXES = ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://")


def to_psycopg_conninfo(url: str) -> str:
    """把 `postgresql+asyncpg://...` 這類 SQLAlchemy URL 換成 psycopg 認得的 `postgresql://...`。"""
    for prefix in _DRIVER_PREFIXES:
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


@asynccontextmanager
async def open_postgres_checkpointer(
    conninfo: str,
    *,
    max_size: int = 10,
    setup: bool = True,
) -> AsyncIterator[AsyncPostgresSaver]:
    """開連線池、建 `AsyncPostgresSaver`，離開時關池。

    用連線池而不是 `from_conn_string` 的單一長連線：單連線沒有重連與健康檢查，
    資料庫重啟或網路斷一次就永久壞掉，之後每一輪對話都失敗。
    `check=check_connection` 讓每次借出連線前先探活，壞掉就丟棄重建。

    `setup=True` 會建 checkpointer 自己的表（冪等）。由部署流程負責 migration 的
    環境傳 `False`。
    """
    if not conninfo:
        raise ValueError("conninfo 不可為空")
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo=to_psycopg_conninfo(conninfo),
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
