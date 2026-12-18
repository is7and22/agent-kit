from __future__ import annotations

import inspect

import pytest
from ingest_fakes import RULES_TEXT, FakeEmbedder

from dev.ingest import (
    Entry,
    HeadingChunker,
    InMemoryChunkStore,
    Indexer,
    Retriever,
    RuleChunkQC,
    TextReader,
)

ENTRY = Entry(id="rules", title="", source="kb-files", source_hash="h1")


async def _doc(text: str = RULES_TEXT):
    return await TextReader().read(text.encode(), "text/markdown", "rules.md")


async def test_second_run_computes_nothing_and_changed_paragraph_only_recomputes_that_chunk() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    indexer = Indexer(store, embedder)
    first = await indexer.index(ENTRY, await _doc())
    assert first.status == "indexed"
    assert first.computed == first.chunks == 2
    again = await indexer.index(ENTRY, await _doc())
    assert again.status == "skipped"
    assert embedder.computed == 2

    changed = RULES_TEXT.replace("開放時間", "開放日期")
    result = await indexer.index(Entry(id="rules", title="", source="kb-files", source_hash="h2"), await _doc(changed))
    assert (result.status, result.computed, result.reused) == ("indexed", 1, 1)
    assert embedder.computed == 3


async def test_same_hash_rerun_after_state_loss_reuses_every_vector() -> None:
    """來源雜湊變了但切出來的文字一樣（例：只改了檔案屬性）：全部沿用。"""
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    await Indexer(store, embedder).index(ENTRY, await _doc())
    result = await Indexer(store, embedder).index(Entry(id="rules", title="", source="kb-files", source_hash="h9"), await _doc())
    assert (result.computed, result.reused) == (0, 2)


async def test_changing_embed_model_recomputes_everything() -> None:
    store = InMemoryChunkStore()
    await Indexer(store, FakeEmbedder("model-a")).index(ENTRY, await _doc())
    other = FakeEmbedder("model-b")
    result = await Indexer(store, other).index(ENTRY, await _doc())
    assert result.status == "indexed"
    assert result.computed == 2
    assert other.computed == 2
    assert {c.embed_model for c in await store.entry_chunks("rules")} == {"model-b"}


async def test_qc_failure_keeps_old_chunks() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    await Indexer(store, embedder).index(ENTRY, await _doc())
    before = await store.entry_chunks("rules")
    strict = Indexer(store, embedder, qc=RuleChunkQC(min_body_chars=10_000))
    result = await strict.index(Entry(id="rules", title="", source="kb-files", source_hash="h2"), await _doc("## 一、總則\n\n短。"))
    assert result.status == "rejected"
    assert result.check is not None and result.check.reasons
    assert await store.entry_chunks("rules") == before
    assert (await store.entry_state("rules")).source_hash == "h1"  # type: ignore[union-attr]


async def test_vectors_saved_per_batch_so_rerun_after_failure_continues() -> None:
    store = InMemoryChunkStore()
    text = await _doc("\n\n".join(f"## 第{i}節\n\n第{i}節的內容。" for i in range(5)))
    failing = FakeEmbedder(fail_on_call=3)
    with pytest.raises(RuntimeError):
        await Indexer(store, failing, batch_size=2).index(ENTRY, text)
    assert await store.entry_chunks("rules") == []
    retry = FakeEmbedder()
    result = await Indexer(store, retry, batch_size=2).index(ENTRY, text)
    assert (result.computed, result.reused) == (1, 4)


async def test_sync_deletions_reports_and_removes_missing_entries() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    indexer = Indexer(store, embedder)
    for entry_id in ("a", "b", "c"):
        await indexer.index(Entry(id=entry_id, title=entry_id, source="kb-files", source_hash="h"), f"條目{entry_id}的內容。")
    await indexer.index(Entry(id="x", title="x", source="other", source_hash="h"), "別的來源。")
    gone = await indexer.sync_deletions("kb-files", ["a", "c"])
    assert gone == ["b"]
    assert await store.entry_chunks("b") == []
    assert await store.list_entry_ids("kb-files") == {"a", "c"}
    assert await store.list_entry_ids("other") == {"x"}


async def test_default_qc_limit_follows_chunker() -> None:
    text = "".join(f"第{i}句寫得比較長一點。" for i in range(80))
    result = await Indexer(InMemoryChunkStore(), FakeEmbedder(), chunker=HeadingChunker(max_chars=2000)).index(ENTRY, text)
    assert result.status == "indexed"


async def test_chunker_version_change_reindexes() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    await Indexer(store, embedder).index(ENTRY, await _doc())
    result = await Indexer(store, embedder, chunker=HeadingChunker(version="heading-2")).index(ENTRY, await _doc())
    assert result.status == "indexed"


def test_search_visible_is_required_without_default() -> None:
    param = inspect.signature(Retriever.search).parameters["visible"]
    assert param.default is inspect.Parameter.empty
    assert param.kind is inspect.Parameter.KEYWORD_ONLY


async def test_search_without_visible_fails_and_with_filter_hides_entries() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    indexer = Indexer(store, embedder)
    await indexer.index(Entry(id="on", title="上架", source="s", source_hash="h"), "期刊借期為七天。")
    await indexer.index(Entry(id="off", title="下架", source="s", source_hash="h"), "期刊借期為七天，不得續借。")
    retriever = Retriever(store, embedder)
    with pytest.raises(TypeError):
        await retriever.search("期刊借多久", 5)  # type: ignore[call-arg]
    hits = await retriever.search("期刊借多久", 5, visible=lambda c: c.entry_id != "off")
    assert [h.chunk.entry_id for h in hits] == ["on"]


async def test_search_ignores_chunks_of_other_embed_model() -> None:
    store = InMemoryChunkStore()
    await Indexer(store, FakeEmbedder("model-a")).index(Entry(id="a", title="", source="s", source_hash="h"), "期刊借期為七天。")
    hits = await Retriever(store, FakeEmbedder("model-b")).search("期刊", 5, visible=lambda c: True)
    assert hits == []


async def test_per_entry_and_neighbors() -> None:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    text = "## 甲\n\n期刊借期七天。\n\n## 乙\n\n期刊不得續借。\n\n## 丙\n\n圖書借期二十一天。"
    await Indexer(store, embedder).index(Entry(id="a", title="", source="s", source_hash="h"), await TextReader().read(text.encode(), "text/markdown", "a"))
    await Indexer(store, embedder).index(Entry(id="b", title="", source="s", source_hash="h"), "期刊借期七天。")
    retriever = Retriever(store, embedder)
    per_entry = await retriever.search("期刊借期七天", 5, visible=lambda c: True, per_entry=True)
    assert sorted(h.chunk.entry_id for h in per_entry) == ["a", "b"]
    [hit] = await retriever.search("期刊不得續借", 1, visible=lambda c: c.entry_id == "a", neighbors=1)
    assert hit.chunk.seq == 1
    assert hit.chunk.body == "期刊借期七天。\n期刊不得續借。\n圖書借期二十一天。"
