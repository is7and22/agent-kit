"""`DocumentReader` 的 Docling 實作。選用安裝 `dev-ingest[docling]`，只裝在讀檔服務那個行程。

    reader = DoclingReader(artifacts_path="/models/docling")   # 部署時預載模型、設 HF_HUB_OFFLINE=1

每頁跑版面辨識；沒有文字層的區域接 RapidOCR。頁首頁尾（頁碼、檔頭）不輸出。
低信心頁：有注入 `PageFallback` 時，OCR 信心低於 `fallback_below` 的頁改用它讀，
沒注入就只記在 `PageStats.ocr_confidence`，由項目判斷要不要轉人工。

Docling 是同步、吃 CPU 的；`read` 丟到執行緒跑，不卡事件迴圈。同一個實例共用已載入的模型。
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import threading
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import OcrMode, PdfPipelineOptions, RapidOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from docling.exceptions import ConversionError
from docling_core.types.doc import DocItemLabel, ListItem, SectionHeaderItem, TableItem, TextItem, TitleItem

from dev.ingest.model import Block, PageStats, ParsedDocument
from dev.ingest.reader import PageFallback, ReadError

if TYPE_CHECKING:
    from docling.datamodel.document import ConversionResult

logger = logging.getLogger(__name__)

# 副檔名只用來讓 Docling 認格式；內容以位元組為準
_SUFFIX = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "text/html": ".html",
    "text/markdown": ".md",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}
SUPPORTED_MIMES = frozenset(_SUFFIX)
# 不輸出的版面標籤：頁首、頁尾、圖說以外的雜項
_SKIP_LABELS = {DocItemLabel.PAGE_HEADER, DocItemLabel.PAGE_FOOTER}


class DoclingReader:
    def __init__(
        self,
        *,
        artifacts_path: str | Path | None = None,
        do_ocr: bool = True,
        force_full_page_ocr: bool = False,
        fallback: PageFallback | None = None,
        fallback_below: float = 0.6,
    ) -> None:
        self._fallback = fallback
        self._fallback_below = fallback_below
        options = PdfPipelineOptions(
            do_ocr=do_ocr,
            ocr_options=RapidOcrOptions(mode=OcrMode.FULL_PAGE if force_full_page_ocr else OcrMode.DEFAULT),
            do_table_structure=True,
            generate_page_images=fallback is not None,
        )
        if artifacts_path is not None:
            options.artifacts_path = str(artifacts_path)
        self._converter = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
        )
        # DocumentConverter 的管線快取不保證可以多執行緒同時用
        self._lock = threading.Lock()
        self.name = f"docling/{version('docling')}"

    async def read(self, data: bytes, mime: str, source_id: str) -> ParsedDocument:
        if mime not in SUPPORTED_MIMES:
            raise ReadError(f"不支援的格式：{mime}")
        result, blocks, pages = await asyncio.to_thread(self._convert_all, data, mime, source_id)
        if self._fallback is not None:
            blocks = await self._apply_fallback(result, blocks, pages)
        return ParsedDocument(source_id=source_id, mime=mime, blocks=tuple(blocks), pages=pages, reader=self.name)

    def _convert_all(self, data: bytes, mime: str, source_id: str) -> tuple[ConversionResult, list[Block], tuple[PageStats, ...]]:
        result = self._convert(data, mime, source_id)
        blocks = _blocks(result)
        return result, blocks, _page_stats(result, blocks)

    def _convert(self, data: bytes, mime: str, source_id: str) -> ConversionResult:
        stream = DocumentStream(name=f"input{_SUFFIX[mime]}", stream=io.BytesIO(data))
        with self._lock:
            try:
                result = self._converter.convert(stream, raises_on_error=True)
            except ConversionError as e:
                raise ReadError(f"{source_id} 讀不了：{e}") from e
        status = str(result.status.value)
        if status not in {"success", "partial_success"}:
            raise ReadError(f"{source_id} 讀不了：狀態 {status}")
        return result

    async def _apply_fallback(self, result: ConversionResult, blocks: list[Block], pages: Sequence[PageStats]) -> list[Block]:
        assert self._fallback is not None
        low = [p.page for p in pages if p.ocr_confidence is not None and p.ocr_confidence < self._fallback_below]
        for page_no in low:
            page = result.document.pages.get(page_no)
            image = page.image.pil_image if page is not None and page.image is not None else None
            if image is None:
                logger.warning("[ingest] 第 %s 頁信心低但拿不到頁面影像，不走替代讀法", page_no)
                continue
            png = await asyncio.to_thread(_png, image)
            replacement = await self._fallback.read(png)
            first = next((i for i, b in enumerate(blocks) if b.page_start == page_no), len(blocks))
            blocks = [b for b in blocks if b.page_start != page_no]
            fixed = [Block(kind=b.kind, text=b.text, level=b.level, table=b.table, page_start=page_no, page_end=page_no) for b in replacement]
            blocks[first:first] = fixed
        return blocks


def _png(image: Any) -> bytes:  # PIL.Image；不為了型別多 import Pillow
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _blocks(result: ConversionResult) -> list[Block]:
    doc = result.document
    out: list[Block] = []
    for item, _depth in doc.iterate_items():
        if getattr(item, "label", None) in _SKIP_LABELS:  # iterate_items 也會回圖片等沒有 label 以外共同屬性的節點
            continue
        pages = [p.page_no for p in getattr(item, "prov", [])]  # 同上：不是每種節點都有 prov
        start, end = (min(pages), max(pages)) if pages else (None, None)
        if isinstance(item, TableItem):
            rows = [[cell.text for cell in row] for row in item.data.grid]
            if rows:
                out.append(Block.of_table(rows, page_start=start, page_end=end))
        elif isinstance(item, TitleItem):
            out.append(Block(kind="heading", text=item.text, level=1, page_start=start, page_end=end))
        elif isinstance(item, SectionHeaderItem):
            out.append(Block(kind="heading", text=item.text, level=item.level + 1, page_start=start, page_end=end))
        elif isinstance(item, ListItem):
            # Docling 把編號拆到 marker；接回去，後處理才認得出「1.」「（一）」
            text = f"{item.marker} {item.text}".strip() if item.marker else item.text
            out.append(Block(kind="paragraph", text=text, page_start=start, page_end=end))
        elif isinstance(item, TextItem) and item.text.strip():
            out.append(Block(kind="paragraph", text=item.text, page_start=start, page_end=end))
    return out


def _page_stats(result: ConversionResult, blocks: Sequence[Block]) -> tuple[PageStats, ...]:
    chars: dict[int, int] = {}
    tables: dict[int, list[int]] = {}
    for block in blocks:
        if block.page_start is None:
            continue
        chars[block.page_start] = chars.get(block.page_start, 0) + len(block.text)
        if block.kind == "table":
            tables.setdefault(block.page_start, []).append(len(block.table[0]))
    page_numbers = sorted(set(result.document.pages) | set(chars))
    stats: list[PageStats] = []
    for page_no in page_numbers:
        score = result.confidence.pages[page_no].ocr_score if page_no in result.confidence.pages else math.nan
        ocr_used = not math.isnan(score)
        cols = tables.get(page_no, [])
        stats.append(
            PageStats(
                page=page_no,
                chars=chars.get(page_no, 0),
                ocr_used=ocr_used,
                ocr_confidence=float(score) if ocr_used else None,
                table_count=len(cols),
                table_cols=tuple(cols),
            )
        )
    return tuple(stats)
