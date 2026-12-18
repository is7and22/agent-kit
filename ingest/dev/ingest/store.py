"""切塊儲存的 port 與記憶體實作。

寫入端只有 `Indexer`：切塊由 `Indexer.index` 與 `Indexer.sync_deletions` 寫，
向量快取只由 `Indexer.index` 寫。項目只讀（`Retriever`、追查報告）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from dev.ingest.model import Chunk, Retrieved


@dataclass(frozen=True)
class SqlVisibility:
    """Postgres 實作的可見條件：一段 SQL 布林式加參數（`%s` 佔位）。切塊表的別名是 `c`。

        SqlVisibility("EXISTS (SELECT 1 FROM kb.items i WHERE i.id = c.entry_id AND i.status = %s)", ("published",))
    """

    condition: str
    params: tuple[object, ...] = ()


ChunkPredicate = Callable[[Chunk], bool]
# 記憶體實作吃函式，Postgres 實作吃 SqlVisibility；給錯種類丟 TypeError
VisibilityFilter = SqlVisibility | ChunkPredicate


@dataclass(frozen=True)
class EntryState:
    """上次入庫時的狀態。三樣都沒變就跳過；換切法或換向量模型都會整組重做。"""

    source: str
    source_hash: str
    chunker_version: str
    embed_model: str


@runtime_checkable
class ChunkStore(Protocol):
    async def replace(
        self, entry_id: str, chunks: Sequence[Chunk], *, state: EntryState, conn: object | None = None
    ) -> None:
        """整組換掉一個條目的切塊與入庫狀態。`conn` 給了就用它（在項目的交易裡），不自己 commit。"""
        ...

    async def entry_state(self, entry_id: str) -> EntryState | None: ...

    async def cached_vectors(self, text_hashes: Collection[str], embed_model: str) -> dict[str, tuple[float, ...]]:
        """已算過的向量：`text_hash → 向量`，只回同一個 `embed_model` 的。"""
        ...

    async def save_vectors(self, embed_model: str, vectors: Mapping[str, Sequence[float]]) -> None:
        """存進向量快取。不跟著項目的交易：算好的向量就算入庫失敗也留著，重跑接著用。"""
        ...

    async def delete_entries(self, entry_ids: Collection[str], *, conn: object | None = None) -> None: ...

    async def list_entry_ids(self, source: str) -> set[str]: ...

    async def entry_chunks(self, entry_id: str) -> list[Chunk]:
        """一個條目的全部切塊，依 seq 排。"""
        ...

    async def search(
        self, vector: Sequence[float], k: int, *, visible: VisibilityFilter, embed_model: str, per_entry: bool = False
    ) -> list[Retrieved]:
        """向量近鄰。只比同一個 `embed_model` 的切塊；`per_entry` 時每個條目只留最像的一段。"""
        ...


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class InMemoryChunkStore:
    """測試與小量資料用。不跨行程、不持久。`conn` 參數忽略。"""

    def __init__(self) -> None:
        self.chunks: dict[str, list[Chunk]] = {}
        self.states: dict[str, EntryState] = {}
        self.vectors: dict[tuple[str, str], tuple[float, ...]] = {}

    async def replace(
        self, entry_id: str, chunks: Sequence[Chunk], *, state: EntryState, conn: object | None = None
    ) -> None:
        for chunk in chunks:
            if chunk.entry_id != entry_id:
                raise ValueError(f"切塊屬於 {chunk.entry_id}，不是 {entry_id}")
            if not chunk.embedding:
                raise ValueError(f"切塊 {chunk.id} 沒有向量")
        self.chunks[entry_id] = sorted(chunks, key=lambda c: c.seq)
        self.states[entry_id] = state

    async def entry_state(self, entry_id: str) -> EntryState | None:
        return self.states.get(entry_id)

    async def cached_vectors(self, text_hashes: Collection[str], embed_model: str) -> dict[str, tuple[float, ...]]:
        return {h: self.vectors[(h, embed_model)] for h in text_hashes if (h, embed_model) in self.vectors}

    async def save_vectors(self, embed_model: str, vectors: Mapping[str, Sequence[float]]) -> None:
        for h, v in vectors.items():
            self.vectors[(h, embed_model)] = tuple(v)

    async def delete_entries(self, entry_ids: Collection[str], *, conn: object | None = None) -> None:
        for entry_id in entry_ids:
            self.chunks.pop(entry_id, None)
            self.states.pop(entry_id, None)

    async def list_entry_ids(self, source: str) -> set[str]:
        return {entry_id for entry_id, state in self.states.items() if state.source == source}

    async def entry_chunks(self, entry_id: str) -> list[Chunk]:
        return list(self.chunks.get(entry_id, []))

    async def search(
        self, vector: Sequence[float], k: int, *, visible: VisibilityFilter, embed_model: str, per_entry: bool = False
    ) -> list[Retrieved]:
        if isinstance(visible, SqlVisibility):
            raise TypeError("InMemoryChunkStore 的 visible 要是函式 (Chunk) -> bool，不是 SqlVisibility")
        scored = [
            (cosine(vector, c.embedding), c)
            for chunks in self.chunks.values()
            for c in chunks
            if c.embed_model == embed_model and visible(c)
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].entry_id, pair[1].seq))
        if per_entry:
            seen: set[str] = set()
            unique = []
            for score, c in scored:
                if c.entry_id not in seen:
                    seen.add(c.entry_id)
                    unique.append((score, c))
            scored = unique
        return [Retrieved(chunk=c, rank=i + 1, score=s) for i, (s, c) in enumerate(scored[:k])]


def without_embedding(chunk: Chunk) -> Chunk:
    return replace(chunk, embedding=())
