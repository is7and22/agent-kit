"""檢索：問句算向量、依項目給的可見條件找近鄰。"""

from __future__ import annotations

from dataclasses import replace

from dev.ingest.embed import Embedder
from dev.ingest.model import Retrieved
from dev.ingest.store import ChunkStore, VisibilityFilter


class Retriever:
    def __init__(self, store: ChunkStore, embedder: Embedder) -> None:
        self._store = store
        self._embedder = embedder

    async def search(
        self,
        query: str,
        k: int,
        *,
        visible: VisibilityFilter,
        per_entry: bool = False,
        neighbors: int = 0,
    ) -> list[Retrieved]:
        """前 k 段。`visible` 必填、沒有預設值：忘了傳就查到下架條目，所以寧可呼叫時就錯。

        - `per_entry`：每個條目只留最像的一段（k 是條目數）
        - `neighbors`：每段前後各補幾段（同條目、依 seq），補的段接在該段的 `text` 前後，名次與分數不變
        """
        if k < 1:
            raise ValueError("k 至少 1")
        vector = await self._embedder.embed_query(query)
        hits = await self._store.search(vector, k, visible=visible, embed_model=self._embedder.model, per_entry=per_entry)
        if neighbors <= 0:
            return hits
        out: list[Retrieved] = []
        cache: dict[str, dict[int, str]] = {}
        for hit in hits:
            entry = hit.chunk.entry_id
            if entry not in cache:
                cache[entry] = {c.seq: c.body for c in await self._store.entry_chunks(entry)}
            bodies = cache[entry]
            seq = hit.chunk.seq
            before = [bodies[s] for s in range(seq - neighbors, seq) if s in bodies]
            after = [bodies[s] for s in range(seq + 1, seq + neighbors + 1) if s in bodies]
            prefix = hit.chunk.text[: len(hit.chunk.text) - len(hit.chunk.body)]
            text = prefix + "\n".join([*before, hit.chunk.body, *after])
            out.append(Retrieved(chunk=replace(hit.chunk, text=text, text_hash=hit.chunk.text_hash), rank=hit.rank, score=hit.score))
        return out

