"""Postgres＋pgvector 實作。要 `AGENT_KIT_TEST_PG_URL`（資料庫要能 `CREATE EXTENSION vector`），沒設就 skip。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from ingest_fakes import DIM, RULES_TEXT, FakeEmbedder

from dev.ingest import Entry, EntryState, Indexer, Retriever, SqlVisibility, TextReader

pytest.importorskip("psycopg")

from psycopg import AsyncConnection

from dev.ingest.postgres import open_postgres_chunk_store

ALL = SqlVisibility("TRUE")


async def _doc(text: str = RULES_TEXT):
    return await TextReader().read(text.encode(), "text/markdown", "rules.md")


def _store(url: str):
    return open_postgres_chunk_store(url, schema="kb", table="kb_chunks", dimensions=DIM)


async def _count(url: str, entry_id: str) -> int:
    async with await AsyncConnection.connect(url) as conn:
        cur = await conn.execute("SELECT count(*) FROM kb.kb_chunks WHERE entry_id = %s", (entry_id,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_index_then_retriever_reads_back_with_visibility(scratch_db: str) -> None:
    async with _store(scratch_db) as store:
        async with await AsyncConnection.connect(scratch_db, autocommit=True) as conn:
            await conn.execute("CREATE TABLE kb.items (id text PRIMARY KEY, status text NOT NULL)")
            await conn.execute("INSERT INTO kb.items VALUES ('on', 'published'), ('off', 'withdrawn')")
        embedder = FakeEmbedder()
        indexer = Indexer(store, embedder)
        await indexer.index(Entry(id="on", title="上架", source="s", source_hash="h"), "期刊借期為七天。")
        await indexer.index(Entry(id="off", title="下架", source="s", source_hash="h"), "期刊借期為七天，不得續借。")
        retriever = Retriever(store, embedder)
        published = SqlVisibility(
            "EXISTS (SELECT 1 FROM kb.items i WHERE i.id = c.entry_id AND i.status = %s)", ("published",)
        )
        hits = await retriever.search("期刊借多久", 5, visible=published)
        assert [h.chunk.entry_id for h in hits] == ["on"]
        assert hits[0].chunk.heading_path == ("上架",)
        assert hits[0].score > 0
        both = await retriever.search("期刊借多久", 5, visible=ALL)
        assert sorted(h.chunk.entry_id for h in both) == ["off", "on"]
        with pytest.raises(TypeError):
            await retriever.search("期刊", 5, visible=lambda c: True)


async def test_replace_failing_midway_leaves_old_chunks(scratch_db: str) -> None:
    async with _store(scratch_db) as store:
        embedder = FakeEmbedder()
        await Indexer(store, embedder).index(Entry(id="rules", title="", source="s", source_hash="h"), await _doc())
        old = await store.entry_chunks("rules")
        assert len(old) == 2
        # 第二段的向量維度不對：DELETE 與第一列 INSERT 都做了，第二列才失敗
        broken = [old[0], replace(old[1], embedding=(1.0, 2.0))]
        state = EntryState(source="s", source_hash="h2", chunker_version="x", embed_model=embedder.model)
        with pytest.raises(Exception, match="dimensions"):
            await store.replace("rules", broken, state=state)
        assert await _count(scratch_db, "rules") == 2
        assert await store.entry_chunks("rules") == old
        assert (await store.entry_state("rules")).source_hash == "h"  # type: ignore[union-attr]


async def test_replace_inside_project_transaction_rolls_back_with_it(scratch_db: str) -> None:
    async with _store(scratch_db) as store:
        embedder = FakeEmbedder()
        indexer = Indexer(store, embedder)
        await indexer.index(Entry(id="rules", title="", source="s", source_hash="h"), await _doc())
        async with await AsyncConnection.connect(scratch_db) as conn:
            with pytest.raises(RuntimeError):
                async with conn.transaction():
                    result = await indexer.index(
                        Entry(id="rules", title="", source="s", source_hash="h2"), await _doc(RULES_TEXT + "\n## 三、附則\n\n新增一段。\n"), conn=conn
                    )
                    assert result.status == "indexed"
                    raise RuntimeError("項目寫條目失敗")
        assert await _count(scratch_db, "rules") == 2
        assert (await store.entry_state("rules")).source_hash == "h"  # type: ignore[union-attr]
        # 向量快取不跟著交易回滾：重跑時新增那段不再算
        retry = FakeEmbedder()
        again = await Indexer(store, retry).index(
            Entry(id="rules", title="", source="s", source_hash="h2"), await _doc(RULES_TEXT + "\n## 三、附則\n\n新增一段。\n")
        )
        assert (again.computed, again.reused) == (0, 3)


async def test_project_conn_outside_transaction_is_refused(scratch_db: str) -> None:
    """沒開交易的連線會讓切塊自己 commit，和條目不同交易；寧可直接丟錯。"""
    async with _store(scratch_db) as store:
        async with await AsyncConnection.connect(scratch_db) as conn:
            with pytest.raises(ValueError, match="交易"):
                await Indexer(store, FakeEmbedder()).index(Entry(id="rules", title="", source="s", source_hash="h"), await _doc(), conn=conn)
        assert await _count(scratch_db, "rules") == 0


async def test_vector_cache_is_keyed_by_embed_model(scratch_db: str) -> None:
    async with _store(scratch_db) as store:
        entry = Entry(id="rules", title="", source="s", source_hash="h")
        a = FakeEmbedder("model-a")
        await Indexer(store, a).index(entry, await _doc())
        hashes = {c.text_hash for c in await store.entry_chunks("rules")}
        assert set(await store.cached_vectors(hashes, "model-a")) == hashes
        assert await store.cached_vectors(hashes, "model-b") == {}
        b = FakeEmbedder("model-b")
        result = await Indexer(store, b).index(entry, await _doc())
        assert (result.computed, b.computed) == (2, 2)
        second = await Indexer(store, b).index(entry, await _doc())
        assert second.status == "skipped"
        assert await Retriever(store, a).search("借閱", 5, visible=ALL) == []
        assert len(await Retriever(store, b).search("借閱", 5, visible=ALL)) == 2


async def test_sync_deletions_and_per_entry(scratch_db: str) -> None:
    async with _store(scratch_db) as store:
        embedder = FakeEmbedder()
        indexer = Indexer(store, embedder)
        await indexer.index(Entry(id="a", title="", source="kb", source_hash="h"), await _doc())
        await indexer.index(Entry(id="b", title="", source="kb", source_hash="h"), "每人每次最多借閱五冊。")
        await indexer.index(Entry(id="z", title="", source="other", source_hash="h"), "別的來源。")
        hits = await Retriever(store, embedder).search("借閱五冊", 5, visible=ALL, per_entry=True)
        assert len({h.chunk.entry_id for h in hits}) == len(hits)
        assert [h.rank for h in hits] == list(range(1, len(hits) + 1))
        assert await indexer.sync_deletions("kb", ["b"]) == ["a"]
        assert await _count(scratch_db, "a") == 0
        assert await store.list_entry_ids("kb") == {"b"}
        assert await store.list_entry_ids("other") == {"z"}
