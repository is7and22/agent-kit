"""讀檔介面：檔案進、`ParsedDocument` 出。

`DocumentReader` 的實作不存任何東西、不查資料庫、不知道條目。重的實作（`DoclingReader`）
放在讀檔服務那個行程，項目端用 `HttpReader` 呼叫它。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from dev.ingest.model import Block, PageStats, ParsedDocument


class ReadError(Exception):
    """檔案讀不了（壞檔、加密、格式不支援、超過上限）。讀檔服務回 422，`reason` 原樣給呼叫端。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@runtime_checkable
class DocumentReader(Protocol):
    async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
        """讀一份檔案。檔案本身有問題丟 `ReadError`；其他例外代表讀檔器自己壞了。"""
        ...


@runtime_checkable
class PageFallback(Protocol):
    """低信心頁的替代讀法（例：視覺模型）。`page_image` 是 PNG；回傳的塊不必帶頁碼，由呼叫端補。"""

    async def read(self, page_image: bytes) -> list[Block]: ...


TEXT_MIMES = frozenset({"text/plain", "text/markdown"})
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


class TextReader:
    """純文字與 Markdown。空行分段；Markdown 的 `#` 行當標題（`#` 的個數就是層級）。

    給測試與純文字來源用。沒有頁的概念，頁碼一律 `None`，`pages` 是空的。
    """

    name = "text/1"

    async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
        if mime not in TEXT_MIMES:
            raise ReadError(f"TextReader 只讀 {sorted(TEXT_MIMES)}，拿到 {mime}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ReadError(f"不是 UTF-8：{e}") from e
        return ParsedDocument(source_id=source_id, mime=mime, blocks=tuple(parse_text(text, markdown=mime == "text/markdown")), reader=self.name)


def parse_text(text: str, *, markdown: bool = False) -> list[Block]:
    blocks: list[Block] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            blocks.append(Block(kind="paragraph", text="\n".join(para).strip()))
            para.clear()

    for raw in text.splitlines():
        line = raw.rstrip()
        heading = _MD_HEADING.match(line) if markdown else None
        if heading:
            flush()
            blocks.append(Block(kind="heading", text=heading.group(2).strip(), level=len(heading.group(1))))
        elif not line.strip():
            flush()
        else:
            para.append(line)
    flush()
    return blocks


def page_stats_from_blocks(blocks: Sequence[Block]) -> tuple[PageStats, ...]:
    """沒有 OCR 資訊時，只從塊算每頁字數與表格欄數。"""
    chars: dict[int, int] = {}
    tables: dict[int, list[int]] = {}
    for block in blocks:
        if block.page_start is None:
            continue
        chars[block.page_start] = chars.get(block.page_start, 0) + len(block.text)
        cols = tables.setdefault(block.page_start, [])
        if block.kind == "table":
            cols.append(len(block.table[0]) if block.table else 0)
    return tuple(
        PageStats(page=p, chars=chars[p], table_count=len(tables[p]), table_cols=tuple(tables[p])) for p in sorted(chars)
    )
