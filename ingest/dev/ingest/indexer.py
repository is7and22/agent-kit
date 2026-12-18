"""入庫流程與刪除同步。切塊表的寫入端只有這裡。"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Literal

from dev.ingest.chunker import Chunker, ChunkQC, HeadingChunker, RuleChunkQC
from dev.ingest.embed import Embedder
from dev.ingest.model import ChunkCheck, Entry, ParsedDocument
from dev.ingest.store import ChunkStore, EntryState

logger = logging.getLogger(__name__)

IndexStatus = Literal["skipped", "indexed", "rejected"]


@dataclass(frozen=True)
class IndexResult:
    """`rejected`：品質檢查不過，什麼都沒寫，舊切塊原樣留著，原因在 `check.reasons`。

    `computed` 是這次實際送去算向量的段數，`reused` 是沿用快取的段數。
    """

    entry_id: str
    status: IndexStatus
    chunks: int = 0
    computed: int = 0
    reused: int = 0
    check: ChunkCheck | None = None


class Indexer:
    def __init__(
        self,
        store: ChunkStore,
        embedder: Embedder,
        *,
        chunker: Chunker | None = None,
        qc: ChunkQC | None = None,
        batch_size: int = 32,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size 至少 1")
        self._store = store
        self._embedder = embedder
        self._chunker = chunker or HeadingChunker()
        # 沒給品質檢查時，上限跟著預設切段器走，免得切段器放寬了、檢查還用舊上限整份拒絕
        if qc is None:
            qc = RuleChunkQC(max_chars=self._chunker.max_chars) if isinstance(self._chunker, HeadingChunker) else RuleChunkQC()
        self._qc = qc
        self._batch = batch_size

    async def index(self, entry: Entry, doc_or_text: ParsedDocument | str, conn: object | None = None) -> IndexResult:
        """入庫一個條目。`conn` 是項目的連線：切塊和條目寫在同一個交易，由項目 commit。

        向量快取每批算完就存（不跟著 `conn` 的交易），中途失敗重跑時已算的不再算。
        """
        state = EntryState(
            source=entry.source,
            source_hash=entry.source_hash,
            chunker_version=self._chunker.version,
            embed_model=self._embedder.model,
        )
        if await self._store.entry_state(entry.id) == state:
            return IndexResult(entry_id=entry.id, status="skipped")

        chunks = self._chunker.split(entry.id, entry.title, doc_or_text)
        check = self._qc.check(chunks)
        if not check.passed:
            logger.warning("[ingest] %s 切段品質檢查不過，保留舊切塊：%s", entry.id, "；".join(check.reasons))
            return IndexResult(entry_id=entry.id, status="rejected", chunks=len(chunks), check=check)

        model = self._embedder.model
        hashes = {c.text_hash for c in chunks}
        vectors = await self._store.cached_vectors(hashes, model)
        missing: dict[str, str] = {}
        for c in chunks:
            if c.text_hash not in vectors:
                missing.setdefault(c.text_hash, c.text)
        todo = list(missing.items())
        for start in range(0, len(todo), self._batch):
            batch = todo[start : start + self._batch]
            computed = await self._embedder.embed([text for _, text in batch])
            if len(computed) != len(batch):
                raise ValueError(f"向量數 {len(computed)} 和輸入數 {len(batch)} 對不上")
            batch_vectors = {h: tuple(v) for (h, _), v in zip(batch, computed, strict=True)}
            await self._store.save_vectors(model, batch_vectors)
            vectors.update(batch_vectors)

        ready = [replace(c, embed_model=model, embedding=tuple(vectors[c.text_hash])) for c in chunks]
        await self._store.replace(entry.id, ready, state=state, conn=conn)
        return IndexResult(
            entry_id=entry.id,
            status="indexed",
            chunks=len(ready),
            computed=len(todo),
            reused=len(chunks) - sum(1 for c in chunks if c.text_hash in missing),
            check=check,
        )

    async def sync_deletions(self, source: str, current_ids: Collection[str], conn: object | None = None) -> list[str]:
        """全量比對：`source` 底下已入庫、但 `current_ids` 裡沒有的條目，刪掉切塊並回傳 id（項目拿去下架條目）。

        `current_ids` 要是來源現有的全部 id。只跑增量時不要呼叫，會把沒傳的都當成已刪除。
        """
        gone = sorted((await self._store.list_entry_ids(source)) - set(current_ids))
        if gone:
            await self._store.delete_entries(gone, conn=conn)
        return gone

