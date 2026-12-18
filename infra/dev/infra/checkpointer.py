"""建 LangGraph 的 Postgres checkpointer。

連線字串由呼叫端給，本模組不讀環境變數、不留模組級全域：拿到的 checkpointer
由組裝根交給 `IntentRouter(checkpointer=...)` 與 `build_copilot_router(get_checkpointer=...)`。

    async with open_postgres_checkpointer(settings.database_url) as cp:
        app.state.checkpointer = cp
        yield

拿到的 saver 是 `SizeWarningPostgresSaver`：單次寫入的序列化大小超過 `warn_bytes` 就記一筆
warning。LangGraph 每一步都把整個 state 寫進 checkpoint，大資料放進 state 不會出錯，
只會讓表越長越大、每步越來越慢；這道警告讓它在 log 看得到。只記 log，不擋寫入。
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, Checkpoint, CheckpointMetadata
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.base import SerializerProtocol
from loguru import logger
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import set_json_dumps
from psycopg_pool import AsyncConnectionPool

# SQLAlchemy 風格的 driver 前綴；psycopg 只認 postgresql://
_DRIVER_PREFIXES = ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://")

_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_SEARCH_PATH_OPT = re.compile(r"search_path\s*=", re.IGNORECASE)


#: saver 收的連線：單一連線或連線池（與 `AsyncPostgresSaver` 相同）
SaverConn = AsyncConnection[DictRow] | AsyncConnectionPool[AsyncConnection[DictRow]]

#: 單次寫入超過這個位元組數就記 warning
DEFAULT_WARN_BYTES = 256 * 1024
#: warning 裡 checkpoint 表 JSONB 欄（內聯的短值與 metadata）的名稱；其餘依通道名
INLINE_PART = "(checkpoint 內聯)"


@dataclass
class _WriteTally:
    """一次 `aput`／`aput_writes` 實際寫進資料庫的位元組數，依來源分。"""

    total: int = 0
    parts: dict[str, int] = field(default_factory=dict)

    def add(self, part: str, size: int) -> None:
        self.total += size
        self.parts[part] = self.parts.get(part, 0) + size


# 寫入期間的計數器。`asyncio.to_thread` 會複製 context，saver 在執行緒裡序列化 blob 時也拿得到；
# psycopg 在 `cursor.execute` 當下同步序列化 JSONB 參數，也在同一個 context
_tally: ContextVar[_WriteTally | None] = ContextVar("checkpoint_write_tally", default=None)


def _count(part: str, data: bytes | None) -> None:
    """把一筆已序列化的資料記進目前的計數器；不在量測中就略過。"""
    tally = _tally.get()
    if tally is not None and data is not None:
        tally.add(part, len(data))


def _measuring_json_dumps(obj: Any) -> bytes:
    """psycopg 的 JSON 序列化：跟預設一樣用 `json.dumps` 再編成 UTF-8，順手記下位元組數。

    checkpoint 表的 JSONB 欄（內聯的短值與 metadata）由 psycopg 序列化，saver 拿不到結果，
    所以掛在這裡量；回傳的 bytes 就是送進資料庫的內容，不多序列化一次。
    """
    data = json.dumps(obj).encode()
    try:
        _count(INLINE_PART, data)
    except Exception as exc:  # 量測不能拖垮寫入
        logger.debug("[Checkpointer] 量 JSONB 大小失敗：{!r}", exc)
    return data


async def _install_json_measure(conn: AsyncConnection[Any]) -> None:
    """連線池每開一條連線就掛上會計量的 JSON 序列化。"""
    set_json_dumps(_measuring_json_dumps, conn)


def _node_of(task_path: str) -> str | None:
    """從 LangGraph 的 task_path（例 `~__pregel_pull, 節點名`）取節點名；取不到回 None。"""
    head, _, rest = task_path.partition(", ")
    if head == "~__pregel_pull" and rest and ", " not in rest:
        return rest
    return None


def _check_size(
    kind: str,
    config: RunnableConfig,
    tally: _WriteTally,
    warn_bytes: int,
    node: str | None,
) -> None:
    """超過門檻就記 warning。"""
    if tally.total <= warn_bytes:
        return
    configurable = config.get("configurable") or {}
    biggest = sorted(tally.parts.items(), key=lambda kv: kv[1], reverse=True)[:3]
    logger.warning(
        "[Checkpointer] 單次寫入 {size} bytes 超過門檻 {limit} bytes"
        "（{kind}，thread_id={thread}，checkpoint_ns={ns!r}，node={node}，最大：{top}）；"
        "大資料放儲存層，state 只放 id",
        size=tally.total,
        limit=warn_bytes,
        kind=kind,
        thread=configurable.get("thread_id"),
        ns=configurable.get("checkpoint_ns", ""),
        node=node or "-",
        top=", ".join(f"{k}={v}" for k, v in biggest),
    )


class SizeWarningPostgresSaver(AsyncPostgresSaver):
    """`AsyncPostgresSaver` 加一道量測：單次寫入的序列化大小超過 `warn_bytes` 記 warning。

    量的是 saver 本來就產生的序列化結果：`_dump_blobs`、`_dump_writes` 的 bytes，加上
    checkpoint 表 JSONB 欄的 bytes（要由 `open_postgres_checkpointer` 開的連線池掛上量測，
    自己建連線時這一塊量不到）。`aput`（每一步的 checkpoint）與 `aput_writes`（各任務的
    寫入，含 `Send` 展開的平行分支）都量。

    只記 log，不擋、不截斷；量測本身出錯吞掉記 debug，寫入照常。`warn_bytes=0` 關閉。
    """

    def __init__(
        self,
        conn: SaverConn,
        *,
        warn_bytes: int = DEFAULT_WARN_BYTES,
        serde: SerializerProtocol | None = None,
    ) -> None:
        if warn_bytes < 0:
            raise ValueError(f"warn_bytes 不可為負數：{warn_bytes}")
        super().__init__(conn, serde=serde)
        self.warn_bytes = warn_bytes

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if not self.warn_bytes:
            return await super().aput(config, checkpoint, metadata, new_versions)
        tally = _WriteTally()
        token = _tally.set(tally)
        try:
            result = await super().aput(config, checkpoint, metadata, new_versions)
        finally:
            _tally.reset(token)
        self._report("checkpoint", config, tally, None)
        return result

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        if not self.warn_bytes:
            return await super().aput_writes(config, writes, task_id, task_path)
        tally = _WriteTally()
        token = _tally.set(tally)
        try:
            await super().aput_writes(config, writes, task_id, task_path)
        finally:
            _tally.reset(token)
        self._report("writes", config, tally, _node_of(task_path))

    def _report(self, kind: str, config: RunnableConfig, tally: _WriteTally, node: str | None) -> None:
        try:
            _check_size(kind, config, tally, self.warn_bytes, node)
        except Exception as exc:  # 量測不能拖垮寫入
            logger.debug("[Checkpointer] 檢查寫入大小失敗：{!r}", exc)

    def _dump_blobs(
        self,
        thread_id: str,
        checkpoint_ns: str,
        values: dict[str, Any],
        versions: ChannelVersions,
    ) -> list[tuple[str, str, str, str, str, bytes | None]]:
        rows = super()._dump_blobs(thread_id, checkpoint_ns, values, versions)
        try:
            for row in rows:
                _count(row[2], row[5])
        except Exception as exc:  # 量測不能拖垮寫入
            logger.debug("[Checkpointer] 量 blob 大小失敗：{!r}", exc)
        return rows

    def _dump_writes(
        self,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
        task_id: str,
        task_path: str,
        writes: Sequence[tuple[str, Any]],
    ) -> list[tuple[str, str, str, str, str, int, str, str, bytes]]:
        rows = super()._dump_writes(thread_id, checkpoint_ns, checkpoint_id, task_id, task_path, writes)
        try:
            for row in rows:
                _count(row[6], row[8])
        except Exception as exc:  # 量測不能拖垮寫入
            logger.debug("[Checkpointer] 量 write 大小失敗：{!r}", exc)
        return rows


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
    warn_bytes: int = DEFAULT_WARN_BYTES,
) -> AsyncIterator[SizeWarningPostgresSaver]:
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

    `warn_bytes`：單次寫入的序列化大小超過它記 warning（見 `SizeWarningPostgresSaver`），
    預設 256 KiB，`0` 關閉。
    """
    if warn_bytes < 0:
        raise ValueError(f"warn_bytes 不可為負數：{warn_bytes}")
    if not conninfo:
        raise ValueError("conninfo 不可為空")
    conninfo = to_psycopg_conninfo(conninfo)
    if schema is not None:
        conninfo = _with_search_path(conninfo, schema)
        if setup:
            await _create_schema(conninfo, schema)
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        conninfo=conninfo,
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection,
        configure=_install_json_measure if warn_bytes else None,
        open=False,
    )
    await pool.open()
    async with pool:
        cp = SizeWarningPostgresSaver(pool, warn_bytes=warn_bytes)
        if setup:
            await cp.setup()
        logger.info("[Checkpointer] AsyncPostgresSaver ready")
        yield cp
