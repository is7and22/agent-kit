"""檔案讀成結構化文字、切段、向量入庫、刪除同步、檢索，與未命中題追查報告。

基本安裝不帶 Docling、psycopg、Starlette；`DoclingReader`、`PostgresChunkStore`、`create_app`
要從各自的模組 import（`dev.ingest.docling_reader`、`dev.ingest.postgres`、`dev.ingest.service`）。
"""

from dev.ingest.chunker import Chunker, ChunkQC, HeadingChunker, RuleChunkQC, split_sentences
from dev.ingest.embed import Embedder, LangChainEmbedder
from dev.ingest.http_reader import HttpReader, ReadServiceError
from dev.ingest.indexer import IndexResult, Indexer
from dev.ingest.model import (
    Block,
    Chunk,
    ChunkCheck,
    Entry,
    MissTrace,
    PageStats,
    ParsedDocument,
    Retrieved,
)
from dev.ingest.postprocess import (
    DEFAULT_POST,
    CjkSpaces,
    CrossPageMerge,
    HeadingLevels,
    PostProcessor,
    run_all,
    strip_cjk_gaps,
)
from dev.ingest.reader import DocumentReader, PageFallback, ReadError, TextReader
from dev.ingest.retriever import Retriever
from dev.ingest.store import (
    ChunkStore,
    EntryState,
    InMemoryChunkStore,
    SqlVisibility,
    VisibilityFilter,
)
from dev.ingest.trace import Gold, Question, TraceSetup, load_questions, trace_misses

__all__ = [
    "DEFAULT_POST",
    "Block",
    "Chunk",
    "ChunkCheck",
    "ChunkQC",
    "ChunkStore",
    "Chunker",
    "CjkSpaces",
    "CrossPageMerge",
    "DocumentReader",
    "Embedder",
    "Entry",
    "EntryState",
    "Gold",
    "HeadingChunker",
    "HeadingLevels",
    "HttpReader",
    "InMemoryChunkStore",
    "IndexResult",
    "Indexer",
    "LangChainEmbedder",
    "MissTrace",
    "PageFallback",
    "PageStats",
    "ParsedDocument",
    "PostProcessor",
    "Question",
    "ReadError",
    "ReadServiceError",
    "Retrieved",
    "Retriever",
    "RuleChunkQC",
    "SqlVisibility",
    "TextReader",
    "TraceSetup",
    "VisibilityFilter",
    "load_questions",
    "run_all",
    "split_sentences",
    "strip_cjk_gaps",
    "trace_misses",
]
