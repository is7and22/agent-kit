"""切段與切段品質檢查。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from dev.ingest.model import Block, Chunk, ChunkCheck, ParsedDocument, heading_prefix, table_text
from dev.ingest.reader import parse_text


@runtime_checkable
class Chunker(Protocol):
    version: str

    def split(self, entry_id: str, title: str, doc_or_text: ParsedDocument | str) -> list[Chunk]: ...


@runtime_checkable
class ChunkQC(Protocol):
    def check(self, chunks: Sequence[Chunk]) -> ChunkCheck: ...


_SENTENCE = re.compile(r"[^。！？!?；;\n]*[。！？!?；;\n]+|[^。！？!?；;\n]+")


def split_sentences(text: str) -> list[str]:
    return [s for s in (m.group(0) for m in _SENTENCE.finditer(text)) if s.strip()]


@dataclass(frozen=True)
class _Piece:
    text: str
    page_start: int | None
    page_end: int | None


@dataclass(frozen=True)
class HeadingChunker:
    """依標題切；段內超過上限再依句子切；每段開頭一行是標題路徑（條目標題 > 各層標題）。

    - `max_chars`：一段的上限字數，含標題路徑那一行
    - `overlap_sentences`：同一節切成多段時，下一段開頭重複上一段最後幾句
    - `version`：切法或參數一改就要換，已入庫的條目會整組重切
    - 表格整張一段；超過上限依列切，每段重複表頭
    - 純文字條目（`str`）：空行分段，標題路徑只有條目標題
    """

    max_chars: int = 600
    overlap_sentences: int = 1
    version: str = "heading-1"

    def split(self, entry_id: str, title: str, doc_or_text: ParsedDocument | str) -> list[Chunk]:
        blocks = parse_text(doc_or_text) if isinstance(doc_or_text, str) else list(doc_or_text.blocks)
        stack: list[tuple[int, str]] = []
        section: list[Block] = []
        out: list[tuple[tuple[str, ...], _Piece]] = []

        def path() -> tuple[str, ...]:
            return tuple(t for t in [title, *(h for _, h in stack)] if t)

        def flush() -> None:
            if section:
                out.extend((path(), piece) for piece in self._section_pieces(path(), section))
                section.clear()

        for block in blocks:
            if block.kind == "heading":
                flush()
                while stack and stack[-1][0] >= block.level:
                    stack.pop()
                stack.append((block.level, block.text.strip()))
            else:
                section.append(block)
        flush()
        return [
            Chunk(
                entry_id=entry_id,
                seq=i,
                text=heading_prefix(p) + piece.text,
                heading_path=p,
                page_start=piece.page_start,
                page_end=piece.page_end,
                chunker_version=self.version,
            )
            for i, (p, piece) in enumerate(out)
        ]

    def _section_pieces(self, path: tuple[str, ...], blocks: Sequence[Block]) -> list[_Piece]:
        budget = max(self.max_chars - len(heading_prefix(path)), 1)
        pieces: list[_Piece] = []
        # 同一節的段落：先依句子攤平（帶頁碼），再裝箱
        sentences: list[_Piece] = []

        def pack() -> None:
            if sentences:
                pieces.extend(self._pack(sentences, budget))
                sentences.clear()

        for block in blocks:
            if block.kind == "table":
                pack()
                pieces.extend(self._table_pieces(block, budget))
                continue
            parts = split_sentences(block.text)
            for j, sentence in enumerate(parts):
                # 段落之間用換行分開：段落最後一句補一個換行
                text = sentence if j < len(parts) - 1 or sentence.endswith("\n") else sentence + "\n"
                sentences.extend(_Piece(t, block.page_start, block.page_end) for t in _hard_cut(text, budget))
        pack()
        return pieces

    def _pack(self, sentences: Sequence[_Piece], budget: int) -> list[_Piece]:
        pieces: list[_Piece] = []
        current: list[_Piece] = []
        new_count = 0  # current 裡不是從上一段重疊過來的句數

        def emit() -> None:
            text = "".join(p.text for p in current).strip()
            if text:
                pieces.append(_Piece(text, _min_page(current), _max_page(current)))

        for sentence in sentences:
            if current and new_count and sum(len(p.text) for p in current) + len(sentence.text) > budget:
                emit()
                keep = current[-self.overlap_sentences :] if self.overlap_sentences else []
                # 重疊的句子加上新句子還是超過上限，就不重疊
                if sum(len(p.text) for p in keep) + len(sentence.text) > budget:
                    keep = []
                current = list(keep)
                new_count = 0
            current.append(sentence)
            new_count += 1
        if new_count:
            emit()
        return pieces

    def _table_pieces(self, block: Block, budget: int) -> list[_Piece]:
        if len(block.text) <= budget or len(block.table) < 2:
            return [_Piece(block.text, block.page_start, block.page_end)]
        header, rows = block.table[0], block.table[1:]
        pieces: list[_Piece] = []
        current: list[tuple[str, ...]] = []
        head = table_text([header])
        for row in rows:
            line = table_text([row])
            if len(head) + 1 + len(line) > budget:
                # 一列本身就超過上限：這一列依字數硬切，每塊照樣帶表頭
                if current:
                    pieces.append(_Piece(table_text([header, *current]), block.page_start, block.page_end))
                    current = []
                room = max(budget - len(head) - 1, 1)
                pieces.extend(_Piece(f"{head}\n{part}", block.page_start, block.page_end) for part in _hard_cut(line, room))
                continue
            if current and len(table_text([header, *current, row])) > budget:
                pieces.append(_Piece(table_text([header, *current]), block.page_start, block.page_end))
                current = []
            current.append(row)
        if current:
            pieces.append(_Piece(table_text([header, *current]), block.page_start, block.page_end))
        return pieces


def _hard_cut(text: str, budget: int) -> list[str]:
    """一句本身就超過上限時，硬切成多塊。"""
    return [text[i : i + budget] for i in range(0, len(text), budget)] or [text]


def _min_page(pieces: Sequence[_Piece]) -> int | None:
    pages = [p.page_start for p in pieces if p.page_start is not None]
    return min(pages) if pages else None


def _max_page(pieces: Sequence[_Piece]) -> int | None:
    pages = [p.page_end for p in pieces if p.page_end is not None]
    return max(pages) if pages else None


@dataclass(frozen=True)
class RuleChunkQC:
    """統計規則：沒有任何段、空段、只有標題、超過上限、同條目內重複段（標題路徑加內文都一樣）、過短。門檻是設定。

    `min_body_chars` 預設 0（不檢查過短）。`max_chars` 要和切段器的上限一致。
    """

    max_chars: int = 600
    min_body_chars: int = 0

    def check(self, chunks: Sequence[Chunk]) -> ChunkCheck:
        reasons: list[str] = []
        if not chunks:
            reasons.append("沒有任何段")
        # 比整段（含標題路徑）：不同節的內文一樣（例：兩條都是「本條刪除。」）是正常的
        texts = Counter(c.text.strip() for c in chunks if c.body.strip())
        for c in chunks:
            body = c.body.strip()
            if not c.text.strip():
                reasons.append(f"第 {c.seq} 段是空的")
            elif not body:
                reasons.append(f"第 {c.seq} 段只有標題")
            elif len(body) < self.min_body_chars:
                reasons.append(f"第 {c.seq} 段過短（{len(body)} 字）")
            if len(c.text) > self.max_chars:
                reasons.append(f"第 {c.seq} 段過長（{len(c.text)} 字，上限 {self.max_chars}）")
        reasons.extend(f"重複段 {n} 次：{text[:40]}" for text, n in texts.items() if n > 1)
        return ChunkCheck(passed=not reasons, reasons=tuple(reasons))
