"""資料模型：讀檔產出、切塊、品質檢查結果、追查紀錄。

`ParsedDocument` 是讀檔服務與入庫之間唯一的形狀，`to_dict`／`from_dict` 就是讀檔服務
`POST /read` 回應的 JSON。改欄位要兩端一起看。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

BlockKind = Literal["heading", "paragraph", "table"]
BLOCK_KINDS: tuple[BlockKind, ...] = ("heading", "paragraph", "table")
Stage = Literal["read", "chunk", "retrieve", "hit", "expect_none"]

JsonValue = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True)
class Block:
    """一塊內容。表格的 `text` 是逐列以 ` | ` 串起來的文字，`table` 是列與欄。

    `level` 只對標題有意義（1 起算，越大越深）；頁碼從 1 起算，沒有頁的格式（docx、txt）是 `None`。
    """

    kind: BlockKind
    text: str
    level: int = 0
    table: tuple[tuple[str, ...], ...] = ()
    page_start: int | None = None
    page_end: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in BLOCK_KINDS:
            raise ValueError(f"不認得的 Block.kind：{self.kind!r}")

    @staticmethod
    def of_table(rows: Sequence[Sequence[str]], *, page_start: int | None = None, page_end: int | None = None) -> Block:
        table = tuple(tuple(cell for cell in row) for row in rows)
        return Block(kind="table", text=table_text(table), table=table, page_start=page_start, page_end=page_end)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "kind": self.kind,
            "text": self.text,
            "level": self.level,
            "table": [list(row) for row in self.table],
            "page_start": self.page_start,
            "page_end": self.page_end,
        }

    @staticmethod
    def from_dict(data: Mapping[str, object]) -> Block:
        kind = data["kind"]
        if kind not in BLOCK_KINDS:
            raise ValueError(f"不認得的 Block.kind：{kind!r}")
        rows = data.get("table") or []
        if not isinstance(rows, list):
            raise ValueError("Block.table 要是列的陣列")
        return Block(
            kind=kind,  # type: ignore[arg-type]  # 上面已驗過是三種之一
            text=str(data["text"]),
            level=_int(data.get("level", 0)),
            table=tuple(tuple(str(cell) for cell in row) for row in rows),
            page_start=_opt_int(data.get("page_start")),
            page_end=_opt_int(data.get("page_end")),
        )


def table_text(table: Sequence[Sequence[str]]) -> str:
    return "\n".join(" | ".join(row) for row in table)


@dataclass(frozen=True)
class PageStats:
    """一頁的讀檔統計，給項目判斷要不要轉人工。`ocr_confidence` 沒跑 OCR 時是 `None`。"""

    page: int
    chars: int
    ocr_used: bool = False
    ocr_confidence: float | None = None
    table_count: int = 0
    table_cols: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "page": self.page,
            "chars": self.chars,
            "ocr_used": self.ocr_used,
            "ocr_confidence": self.ocr_confidence,
            "table_count": self.table_count,
            "table_cols": list(self.table_cols),
        }

    @staticmethod
    def from_dict(data: Mapping[str, object]) -> PageStats:
        cols = data.get("table_cols") or []
        if not isinstance(cols, list):
            raise ValueError("PageStats.table_cols 要是陣列")
        conf = data.get("ocr_confidence")
        return PageStats(
            page=_int(data["page"]),
            chars=_int(data["chars"]),
            ocr_used=bool(data.get("ocr_used", False)),
            ocr_confidence=None if conf is None else float(conf),  # type: ignore[arg-type]  # JSON 數字
            table_count=_int(data.get("table_count", 0)),
            table_cols=tuple(_int(c) for c in cols),
        )


@dataclass(frozen=True)
class ParsedDocument:
    """一份檔案讀出來的結果。`reader` 是實作名與版本（例：`docling/2.159.1`）。"""

    source_id: str
    mime: str
    blocks: tuple[Block, ...]
    pages: tuple[PageStats, ...] = ()
    reader: str = ""

    def with_blocks(self, blocks: Sequence[Block]) -> ParsedDocument:
        return replace(self, blocks=tuple(blocks))

    def text(self) -> str:
        """全文，一塊一行。追查報告判「讀檔漏字」用的就是它。"""
        return "\n".join(block.text for block in self.blocks)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "source_id": self.source_id,
            "mime": self.mime,
            "blocks": [b.to_dict() for b in self.blocks],
            "pages": [p.to_dict() for p in self.pages],
            "reader": self.reader,
        }

    @staticmethod
    def from_dict(data: Mapping[str, object]) -> ParsedDocument:
        blocks = data.get("blocks") or []
        pages = data.get("pages") or []
        if not isinstance(blocks, list) or not isinstance(pages, list):
            raise ValueError("ParsedDocument.blocks 與 pages 要是陣列")
        return ParsedDocument(
            source_id=str(data["source_id"]),
            mime=str(data["mime"]),
            blocks=tuple(Block.from_dict(b) for b in blocks),
            pages=tuple(PageStats.from_dict(p) for p in pages),
            reader=str(data.get("reader", "")),
        )


@dataclass(frozen=True)
class Chunk:
    """一段。`text` 開頭是標題路徑那一行，向量就是對 `text` 算的。

    `text_hash` 由 `text` 算出；向量沿用的鍵是 `(text_hash, embed_model)`。
    `embedding` 在切段後是空的，入庫前由 `Indexer` 補上。
    """

    entry_id: str
    seq: int
    text: str
    heading_path: tuple[str, ...]
    page_start: int | None
    page_end: int | None
    chunker_version: str
    text_hash: str = ""
    embed_model: str = ""
    embedding: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if not self.text_hash:
            object.__setattr__(self, "text_hash", text_hash(self.text))  # frozen dataclass 在建構時補衍生欄位的標準做法

    @property
    def id(self) -> str:
        return chunk_id(self.entry_id, self.seq)

    @property
    def body(self) -> str:
        """去掉標題路徑那一行之後的內文。"""
        prefix = heading_prefix(self.heading_path)
        return self.text[len(prefix) :] if prefix and self.text.startswith(prefix) else self.text


def chunk_id(entry_id: str, seq: int) -> str:
    return f"{entry_id}#{seq}"


def heading_prefix(path: Sequence[str]) -> str:
    """標題路徑那一行（含換行）。沒有標題時是空字串。"""
    return " > ".join(path) + "\n" if path else ""


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ChunkCheck:
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Entry:
    """要入庫的條目。`source` 是來源名（刪除同步以它為範圍），`source_hash` 由項目算（例：原檔雜湊）。"""

    id: str
    title: str
    source: str
    source_hash: str


@dataclass(frozen=True)
class Retrieved:
    """檢索結果的一段。`rank` 從 1 起算，`score` 是 cosine 相似度（越大越像）。"""

    chunk: Chunk
    rank: int
    score: float


@dataclass(frozen=True)
class MissTrace:
    """一題一個 gold 的追查結果。給 AI 讀，輸出成 JSONL 一行一筆。

    `stage`：`read` 引文不在讀出的文字裡；`chunk` 在讀出的文字裡、但沒有任何一段包含它；
    `retrieve` 有段包含、但不在前 k 名；`hit` 在前 k 名；`expect_none` 這題本來就不該有答案
    （看 `retrieved` 的分數判斷有沒有誤命中）。
    """

    question_id: str
    question: str
    gold_entry_id: str | None
    evidence: str | None
    stage: Stage
    parsed_hit: bool | None
    chunk_ids_containing: tuple[str, ...]
    retrieved: tuple[Retrieved, ...] = field(default=())

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "question_id": self.question_id,
            "question": self.question,
            "gold_entry_id": self.gold_entry_id,
            "evidence": self.evidence,
            "stage": self.stage,
            "parsed_hit": self.parsed_hit,
            "chunk_ids_containing": list(self.chunk_ids_containing),
            "retrieved": [
                {"chunk_id": r.chunk.id, "rank": r.rank, "score": round(r.score, 6), "text": r.chunk.text[:200]}
                for r in self.retrieved
            ],
        }


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"要整數，拿到 {value!r}")
    return value


def _opt_int(value: object) -> int | None:
    return None if value is None else _int(value)
