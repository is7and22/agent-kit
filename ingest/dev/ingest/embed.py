"""向量：`Embedder` port 與包 LangChain `Embeddings` 的實作。

本子套件不 import LangChain：`LangChainEmbedder` 只要求物件有 `aembed_documents`、`aembed_query`，
LangChain 的 `Embeddings` 都有。模型由項目注入（經項目的模型閘道）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """`model` 是向量沿用的鍵的一半：換模型、換維度、換前處理都要換名字。"""

    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class _LcEmbeddings(Protocol):
    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def aembed_query(self, text: str) -> list[float]: ...


class LangChainEmbedder:
    def __init__(self, embeddings: _LcEmbeddings, *, model: str) -> None:
        self._embeddings = embeddings
        self.model = model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = await self._embeddings.aembed_documents(list(texts))
        if len(vectors) != len(texts):
            raise ValueError(f"向量數 {len(vectors)} 和輸入數 {len(texts)} 對不上")
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return await self._embeddings.aembed_query(text)
