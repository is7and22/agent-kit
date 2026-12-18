"""`ChunkStore` 的 Postgres＋pgvector 實作。選用安裝 `dev-ingest[postgres]`。

    async with open_postgres_chunk_store(url, schema="kb", table="kb_chunks", dimensions=1024) as store:
        indexer = Indexer(store, embedder)
        async with await psycopg.AsyncConnection.connect(url) as conn:
            async with conn.transaction():
                await write_entry(conn, ...)                  # 項目自己的條目表
                await indexer.index(entry, doc, conn=conn)   # 同一個交易換切塊

schema、表名、維度都由項目給，本模組不讀環境變數。建三張表：

- `{table}`：切塊（`entry_id, seq` 為主鍵）
- `{table}_entries`：每個條目上次入庫的狀態（來源、來源雜湊、切法版本、向量模型）
- `{table}_vectors`：向量快取（`text_hash, embed_model` 為主鍵）

`setup=True` 會 `CREATE EXTENSION IF NOT EXISTS vector` 與建表，要有對應權限；正式環境可由
migration 帳號跑一次 `setup()`，agent 用的帳號 `setup=False`。

沒有建近鄰索引：資料量大時自己加 `CREATE INDEX ... USING hnsw (embedding vector_cosine_ops)`，
並在查詢前 `SET hnsw.iterative_scan = relaxed_order`（pgvector 0.8 起），否則可見條件濾掉太多時
回來的筆數會少於 k。
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from dev.ingest.model import Chunk, Retrieved
from dev.ingest.store import EntryState, SqlVisibility, VisibilityFilter

_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_DRIVER_PREFIXES = ("postgresql+asyncpg://", "postgresql+psycopg://", "postgresql+psycopg2://")


def to_psycopg_conninfo(url: str) -> str:
    for prefix in _DRIVER_PREFIXES:
        if url.startswith(prefix):
            return "postgresql://" + url[len(prefix) :]
    return url


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _parse_vector(text: str) -> tuple[float, ...]:
    return tuple(float(v) for v in text.strip("[]").split(",")) if text.strip("[]") else ()


_DDL = """
CREATE TABLE IF NOT EXISTS {chunks} (
    entry_id text NOT NULL,
    seq integer NOT NULL,
    text text NOT NULL,
    heading_path jsonb NOT NULL,
    page_start integer,
    page_end integer,
    chunker_version text NOT NULL,
    text_hash text NOT NULL,
    embed_model text NOT NULL,
    embedding vector({dim}) NOT NULL,
    PRIMARY KEY (entry_id, seq)
);
CREATE TABLE IF NOT EXISTS {entries} (
    entry_id text PRIMARY KEY,
    source text NOT NULL,
    source_hash text NOT NULL,
    chunker_version text NOT NULL,
    embed_model text NOT NULL,
    indexed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS {entries_source_idx} ON {entries} (source);
CREATE TABLE IF NOT EXISTS {vectors} (
    text_hash text NOT NULL,
    embed_model text NOT NULL,
    embedding vector({dim}) NOT NULL,
    PRIMARY KEY (text_hash, embed_model)
);
"""

_COLUMNS = "c.entry_id, c.seq, c.text, c.heading_path, c.page_start, c.page_end, c.chunker_version, c.text_hash, c.embed_model, c.embedding::text"


class PostgresChunkStore:
    def __init__(self, pool: AsyncConnectionPool[Any], *, schema: str, table: str, dimensions: int) -> None:
        for name in (schema, table):
            if not _NAME.fullmatch(name):
                raise ValueError(f"schema 與表名只收小寫英數與底線：{name!r}")
        if dimensions < 1:
            raise ValueError("dimensions 至少 1")
        self._pool = pool
        self._dim = dimensions
        self._schema = schema
        self._chunks = sql.Identifier(schema, table)
        self._entries = sql.Identifier(schema, f"{table}_entries")
        self._vectors = sql.Identifier(schema, f"{table}_vectors")
        self._entries_source_idx = sql.Identifier(f"{table}_entries_source_idx")

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self._schema)))
            await conn.execute(
                sql.SQL(_DDL).format(
                    chunks=self._chunks,
                    entries=self._entries,
                    vectors=self._vectors,
                    entries_source_idx=self._entries_source_idx,
                    dim=sql.Literal(self._dim),
                )
            )

    @asynccontextmanager
    async def _conn(self, conn: object | None) -> AsyncIterator[AsyncConnection[Any]]:
        """給了項目的連線就在它的交易裡開 savepoint；沒給就從連線池拿一條、自己 commit。

        項目的連線一定要已經在交易裡：沒開交易的連線，這裡的 `transaction()` 會變成最外層、離開就 commit，
        切塊就不再和條目同一個交易，項目回滾也收不回來。寧可直接丟錯。
        """
        if conn is None:
            async with self._pool.connection() as own, own.transaction():
                yield own
            return
        if not isinstance(conn, AsyncConnection):
            raise TypeError(f"conn 要是 psycopg.AsyncConnection，拿到 {type(conn).__name__}")
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise ValueError("conn 要在項目的交易裡（先 `async with conn.transaction():` 再傳進來）")
        async with conn.transaction():
            yield conn

    async def replace(
        self, entry_id: str, chunks: Sequence[Chunk], *, state: EntryState, conn: object | None = None
    ) -> None:
        for chunk in chunks:
            if chunk.entry_id != entry_id:
                raise ValueError(f"切塊屬於 {chunk.entry_id}，不是 {entry_id}")
        async with self._conn(conn) as c:
            await c.execute(sql.SQL("DELETE FROM {} WHERE entry_id = %s").format(self._chunks), (entry_id,))
            async with c.cursor() as cur:
                await cur.executemany(
                    sql.SQL(
                        "INSERT INTO {} (entry_id, seq, text, heading_path, page_start, page_end, chunker_version,"
                        " text_hash, embed_model, embedding) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)"
                    ).format(self._chunks),
                    [
                        (
                            ch.entry_id,
                            ch.seq,
                            ch.text,
                            json.dumps(list(ch.heading_path), ensure_ascii=False),
                            ch.page_start,
                            ch.page_end,
                            ch.chunker_version,
                            ch.text_hash,
                            ch.embed_model,
                            _vector_literal(ch.embedding),
                        )
                        for ch in chunks
                    ],
                )
            await c.execute(
                sql.SQL(
                    "INSERT INTO {} (entry_id, source, source_hash, chunker_version, embed_model) VALUES (%s, %s, %s, %s, %s)"
                    " ON CONFLICT (entry_id) DO UPDATE SET source = EXCLUDED.source, source_hash = EXCLUDED.source_hash,"
                    " chunker_version = EXCLUDED.chunker_version, embed_model = EXCLUDED.embed_model, indexed_at = now()"
                ).format(self._entries),
                (entry_id, state.source, state.source_hash, state.chunker_version, state.embed_model),
            )

    async def entry_state(self, entry_id: str) -> EntryState | None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                sql.SQL("SELECT source, source_hash, chunker_version, embed_model FROM {} WHERE entry_id = %s").format(self._entries),
                (entry_id,),
            )
            row = await cur.fetchone()
        return None if row is None else EntryState(source=row[0], source_hash=row[1], chunker_version=row[2], embed_model=row[3])

    async def cached_vectors(self, text_hashes: Collection[str], embed_model: str) -> dict[str, tuple[float, ...]]:
        if not text_hashes:
            return {}
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                sql.SQL("SELECT text_hash, embedding::text FROM {} WHERE embed_model = %s AND text_hash = ANY(%s)").format(self._vectors),
                (embed_model, list(text_hashes)),
            )
            rows = await cur.fetchall()
        return {h: _parse_vector(v) for h, v in rows}

    async def save_vectors(self, embed_model: str, vectors: Mapping[str, Sequence[float]]) -> None:
        if not vectors:
            return
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                sql.SQL(
                    "INSERT INTO {} (text_hash, embed_model, embedding) VALUES (%s, %s, %s::vector) ON CONFLICT DO NOTHING"
                ).format(self._vectors),
                [(h, embed_model, _vector_literal(v)) for h, v in vectors.items()],
            )

    async def delete_entries(self, entry_ids: Collection[str], *, conn: object | None = None) -> None:
        if not entry_ids:
            return
        ids = list(entry_ids)
        async with self._conn(conn) as c:
            await c.execute(sql.SQL("DELETE FROM {} WHERE entry_id = ANY(%s)").format(self._chunks), (ids,))
            await c.execute(sql.SQL("DELETE FROM {} WHERE entry_id = ANY(%s)").format(self._entries), (ids,))

    async def list_entry_ids(self, source: str) -> set[str]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql.SQL("SELECT entry_id FROM {} WHERE source = %s").format(self._entries), (source,))
            return {row[0] for row in await cur.fetchall()}

    async def entry_chunks(self, entry_id: str) -> list[Chunk]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                sql.SQL("SELECT " + _COLUMNS + " FROM {} c WHERE c.entry_id = %s ORDER BY c.seq").format(self._chunks),
                (entry_id,),
            )
            return [_chunk(row) for row in await cur.fetchall()]

    async def search(
        self, vector: Sequence[float], k: int, *, visible: VisibilityFilter, embed_model: str, per_entry: bool = False
    ) -> list[Retrieved]:
        if not isinstance(visible, SqlVisibility):
            raise TypeError("PostgresChunkStore 的 visible 要是 SqlVisibility")
        literal = _vector_literal(vector)
        base = sql.SQL(
            "SELECT " + _COLUMNS + ", 1 - (c.embedding <=> %s::vector) AS score FROM {} c"
            " WHERE c.embed_model = %s AND ({})"
        ).format(self._chunks, sql.SQL(visible.condition))  # type: ignore[arg-type]  # 項目給的條件，參數另外綁
        params: list[object] = [literal, embed_model, *visible.params]
        if per_entry:
            query = sql.SQL(
                "SELECT * FROM (SELECT DISTINCT ON (entry_id) * FROM ({}) q ORDER BY entry_id, score DESC, seq) d"
                " ORDER BY score DESC, entry_id, seq LIMIT %s"
            ).format(base)
        else:
            query = sql.SQL("{} ORDER BY c.embedding <=> %s::vector, c.entry_id, c.seq LIMIT %s").format(base)
            params.append(literal)
        params.append(k)
        async with self._pool.connection() as conn:
            cur = await conn.execute(query, params)
            rows = await cur.fetchall()
        return [Retrieved(chunk=_chunk(row[:10]), rank=i + 1, score=float(row[10])) for i, row in enumerate(rows)]


def _chunk(row: Sequence[Any]) -> Chunk:
    path = row[3] if isinstance(row[3], list) else json.loads(row[3])
    return Chunk(
        entry_id=row[0],
        seq=row[1],
        text=row[2],
        heading_path=tuple(path),
        page_start=row[4],
        page_end=row[5],
        chunker_version=row[6],
        text_hash=row[7],
        embed_model=row[8],
        embedding=_parse_vector(row[9]),
    )


@asynccontextmanager
async def open_postgres_chunk_store(
    url: str, *, schema: str, table: str, dimensions: int, setup: bool = True, max_size: int = 5
) -> AsyncIterator[PostgresChunkStore]:
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        to_psycopg_conninfo(url), min_size=1, max_size=max_size, open=False, kwargs={"autocommit": True}
    )
    await pool.open()
    try:
        store = PostgresChunkStore(pool, schema=schema, table=table, dimensions=dimensions)
        if setup:
            await store.setup()
        yield store
    finally:
        await pool.close()
