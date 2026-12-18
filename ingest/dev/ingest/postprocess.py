"""讀檔後處理。三個預設實作都只看 `ParsedDocument`，不依賴 Docling。

順序建議 `[CjkSpaces(), CrossPageMerge(), HeadingLevels()]`（`DEFAULT_POST`）：先刪多餘空白，
跨頁合併比對句末標點時才不會被頁尾的空白擋住。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol, runtime_checkable

from dev.ingest.model import Block, ParsedDocument


@runtime_checkable
class PostProcessor(Protocol):
    def run(self, doc: ParsedDocument) -> ParsedDocument: ...


def run_all(doc: ParsedDocument, steps: Sequence[PostProcessor]) -> ParsedDocument:
    for step in steps:
        doc = step.run(doc)
    return doc


# 中日韓表意文字、相容表意文字、全形標點與符號、中文標點
_CJK = "\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
_CJK_GAP = re.compile(rf"(?<=[{_CJK}])\s+(?=[{_CJK}])")


def strip_cjk_gaps(text: str) -> str:
    """只刪兩個中文字（含全形標點）之間的空白與換行；英數之間、中英之間的空白不動。"""
    return _CJK_GAP.sub("", text)


class CjkSpaces:
    """刪 PDF 換行處在中文字之間多插的空白。表格每格也做。"""

    def run(self, doc: ParsedDocument) -> ParsedDocument:
        blocks: list[Block] = []
        for block in doc.blocks:
            if block.kind == "table":
                rows = [[strip_cjk_gaps(cell) for cell in row] for row in block.table]
                blocks.append(Block.of_table(rows, page_start=block.page_start, page_end=block.page_end))
            else:
                blocks.append(replace(block, text=strip_cjk_gaps(block.text)))
        return doc.with_blocks(blocks)


# 句末標點：段落結尾是這些就不和下一頁開頭合併
SENTENCE_END = "。！？!?…」』）)"

# 預設的標題樣式，由淺到深。每一種是一層
DEFAULT_HEADING_PATTERNS: tuple[str, ...] = (
    r"第[一二三四五六七八九十百零〇\d]+[章編]",
    r"第[一二三四五六七八九十百零〇\d]+[節條]",
    r"[一二三四五六七八九十百]+、",
    r"[（(][一二三四五六七八九十百]+[）)]",
    r"\d+[.、．](?!\d)",
    r"[（(]\d+[）)]",
)
DEFAULT_MAX_HEADING_CHARS = 30


def heading_style(text: str, patterns: Sequence[re.Pattern[str]]) -> int | None:
    """文字開頭符合第幾種編號樣式；都不符合回 None。"""
    for i, pattern in enumerate(patterns):
        if pattern.match(text):
            return i
    return None


def short_line(text: str, max_chars: int) -> bool:
    """像標題的短行：不超過 max_chars、單行、結尾不是句末或分句標點。"""
    text = text.strip()
    return bool(text) and len(text) <= max_chars and "\n" not in text and text[-1] not in "。！？!?；;，,"


def compile_patterns(patterns: Sequence[str]) -> list[re.Pattern[str]]:
    return [re.compile(rf"^\s*{p}") for p in patterns]


def looks_like_heading(block: Block, patterns: Sequence[re.Pattern[str]], max_chars: int) -> bool:
    """已標成標題，或是開頭有編號的短行（Docling 常把這種短行認成清單項或段落）。"""
    if block.kind == "heading":
        return True
    return block.kind == "paragraph" and heading_style(block.text, patterns) is not None and short_line(block.text, max_chars)


def _join(left: str, right: str) -> str:
    if not left or not right:
        return left + right
    if re.match(rf"[{_CJK}]", left[-1]) and re.match(rf"[{_CJK}]", right[0]):
        return left + right
    return f"{left} {right}"


@dataclass(frozen=True)
class CrossPageMerge:
    """跨頁延續合併。只看相鄰兩頁的交界：上頁最後一塊與下頁第一塊。

    - 表格：兩塊都是表、欄數相同就合成一張；下頁第一列和表頭一樣（重複表頭）就拿掉
    - 段落：上頁最後一塊是段落、結尾不是句末標點，下頁第一塊也是段落就接起來。
      任一邊看起來是標題（開頭有編號的短行，例「二、借閱規定」「1. 一般規定」）就不接：
      這時它們多半還沒被 `HeadingLevels` 升成標題
    """

    sentence_end: str = SENTENCE_END
    heading_patterns: tuple[str, ...] = DEFAULT_HEADING_PATTERNS
    max_heading_chars: int = DEFAULT_MAX_HEADING_CHARS

    def run(self, doc: ParsedDocument) -> ParsedDocument:
        patterns = compile_patterns(self.heading_patterns)
        out: list[Block] = []
        for block in doc.blocks:
            prev = out[-1] if out else None
            if prev is not None and _page_break_between(prev, block):
                merged = self._merge(prev, block, patterns)
                if merged is not None:
                    out[-1] = merged
                    continue
            out.append(block)
        return doc.with_blocks(out)

    def _merge(self, prev: Block, nxt: Block, patterns: Sequence[re.Pattern[str]]) -> Block | None:
        if prev.kind == "table" and nxt.kind == "table" and prev.table and nxt.table and len(prev.table[0]) == len(nxt.table[0]):
            rows = list(nxt.table)
            if rows and rows[0] == prev.table[0]:
                rows = rows[1:]
            return Block.of_table([*prev.table, *rows], page_start=prev.page_start, page_end=nxt.page_end)
        if prev.kind == "paragraph" and nxt.kind == "paragraph":
            if looks_like_heading(prev, patterns, self.max_heading_chars) or looks_like_heading(nxt, patterns, self.max_heading_chars):
                return None
            tail = prev.text.rstrip()
            if tail and tail[-1] not in self.sentence_end:
                return replace(prev, text=_join(tail, nxt.text.lstrip()), page_end=nxt.page_end)
        return None


def _page_break_between(prev: Block, nxt: Block) -> bool:
    if prev.page_end is None or nxt.page_start is None:
        return False
    return nxt.page_start == prev.page_end + 1


@dataclass(frozen=True)
class HeadingLevels:
    """依編號樣式重建標題階層（Docling 對 PDF 的標題一律輸出同一層）。

    - 文字開頭符合 `patterns` 第 i 種的標題，層級是它在「這份文件實際出現的樣式」裡的名次加 `base`。
      只用到「一、」「（一）」「1.」三種的文件，就是 base+0、base+1、base+2，不會因為沒有「第一章」而空一層
    - 沒有編號的標題（通常是文件名）放最淺：`base - 1`
    - 段落開頭符合樣式、字數不超過 `max_heading_chars`、結尾不是句末標點的，升成標題
      （Docling 會把「1. 一般規定」這種短行認成清單項）
    """

    patterns: tuple[str, ...] = DEFAULT_HEADING_PATTERNS
    max_heading_chars: int = DEFAULT_MAX_HEADING_CHARS
    base: int = 2

    def run(self, doc: ParsedDocument) -> ParsedDocument:
        compiled = compile_patterns(self.patterns)

        def style(block: Block) -> int | None:
            if block.kind == "table":
                return None
            i = heading_style(block.text, compiled)
            if i is not None and (block.kind == "heading" or short_line(block.text, self.max_heading_chars)):
                return i
            return None

        styles = [style(b) for b in doc.blocks]
        used = sorted({s for s in styles if s is not None})
        rank = {s: i for i, s in enumerate(used)}
        out: list[Block] = []
        for block, s in zip(doc.blocks, styles, strict=True):
            if s is not None:
                out.append(replace(block, kind="heading", level=self.base + rank[s]))
            elif block.kind == "heading":
                out.append(replace(block, level=max(self.base - 1, 1)))
            else:
                out.append(block)
        return doc.with_blocks(out)


DEFAULT_POST: tuple[PostProcessor, ...] = (CjkSpaces(), CrossPageMerge(), HeadingLevels())


__all__ = [
    "DEFAULT_HEADING_PATTERNS",
    "DEFAULT_POST",
    "CjkSpaces",
    "CrossPageMerge",
    "HeadingLevels",
    "PostProcessor",
    "run_all",
    "strip_cjk_gaps",
]
