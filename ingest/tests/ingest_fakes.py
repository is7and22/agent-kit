"""測試用的假 embedder 與假讀檔器。不接任何真實模型。"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

from dev.ingest import Block, ParsedDocument, ReadError

DIM = 64


def char_vector(text: str) -> list[float]:
    """字元單字與雙字雜湊到 DIM 維、正規化。字面越像，cosine 越高；可重現。"""
    vec = [0.0] * DIM
    chars = [c for c in text if not c.isspace()]
    grams = chars + [a + b for a, b in zip(chars, chars[1:], strict=False)]
    for g in grams:
        h = int.from_bytes(hashlib.md5(g.encode("utf-8")).digest()[:4], "big")
        vec[h % DIM] += 1.0 if len(g) == 1 else 2.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class FakeEmbedder:
    """記錄每次送去算的文字。`fail_on_call` 指定第幾次呼叫（從 1 起算）丟例外。"""

    def __init__(self, model: str = "fake-embed-1", *, fail_on_call: int | None = None) -> None:
        self.model = model
        self.calls: list[list[str]] = []
        self._fail_on = fail_on_call

    @property
    def computed(self) -> int:
        return sum(len(c) for c in self.calls)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._fail_on is not None and len(self.calls) + 1 == self._fail_on:
            self.calls.append([])
            raise RuntimeError("假 embedder 故意失敗")
        self.calls.append(list(texts))
        return [char_vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return char_vector(text)


class FakeReader:
    """bytes 當 UTF-8 純文字，每行一段；內容是 `BROKEN` 就丟 ReadError。"""

    name = "fake/1"

    async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
        if data == b"BROKEN":
            raise ReadError("假讀檔器：壞檔")
        lines = [line for line in data.decode("utf-8").splitlines() if line.strip()]
        blocks = tuple(Block(kind="paragraph", text=line, page_start=1, page_end=1) for line in lines)
        return ParsedDocument(source_id=source_id, mime=mime, blocks=blocks, reader=self.name)


RULES_TEXT = """\
# 範例社區圖書室使用規章

## 一、總則

本規章說明社區圖書室的開放時間、借閱方式與違規處理。

## 二、借閱規定

每人每次最多借閱五冊，借期為二十一天，到期前可續借一次。

當期期刊僅供室內閱覽，過期期刊借期為七天。
"""
