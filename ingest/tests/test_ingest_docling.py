"""DoclingReader 的整合測試：真的跑 Docling（不下載模型，要事先在快取或用 artifacts_path）。

沒裝 `dev-ingest[docling]` 就整個 skip。跑法：

    uv pip install 'docling[rapidocr]'
    HF_HUB_OFFLINE=1 uv run pytest -m docling ingest/tests
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

pytest.importorskip("docling", reason="沒裝 dev-ingest[docling]")

from dev.ingest import DEFAULT_POST, HttpReader, ParsedDocument, ReadError, run_all
from dev.ingest.docling_reader import DoclingReader

pytestmark = pytest.mark.docling

DATA = Path(__file__).parent / "data"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILES = [("rules.pdf", "application/pdf"), ("rules.docx", DOCX)]
_CJK_GAP = __import__("re").compile(r"[\u4e00-\u9fff，。；、]\s+[\u4e00-\u9fff，。；、]")


@pytest.fixture(scope="module")
def reader() -> DoclingReader:
    return DoclingReader(artifacts_path=os.environ.get("DOCLING_ARTIFACTS_PATH") or None)


async def _read(reader: DoclingReader, name: str, mime: str) -> ParsedDocument:
    return run_all(await reader.read((DATA / name).read_bytes(), mime, name), DEFAULT_POST)


def _summary(doc: ParsedDocument) -> list[str]:
    return [f"{b.kind}:{b.level}:{b.page_start}-{b.page_end}:{b.text[:40]}" for b in doc.blocks]


@pytest.mark.parametrize(("name", "mime"), FILES)
async def test_heading_hierarchy_has_at_least_three_levels(reader: DoclingReader, name: str, mime: str) -> None:
    doc = await _read(reader, name, mime)
    levels = {b.text: b.level for b in doc.blocks if b.kind == "heading"}
    assert levels["範例社區圖書室使用規章"] < levels["一、總則"] < levels["（一）目的"] < levels["1. 一般圖書"], _summary(doc)
    assert levels["二、借閱規定"] == levels["一、總則"] == levels["三、附則"]
    assert levels["（一）借閱期限"] == levels["（二）逾期處理"] == levels["（一）目的"]
    assert levels["2. 期刊"] == levels["1. 一般圖書"]


@pytest.mark.parametrize(("name", "mime"), FILES)
async def test_cross_page_table_and_sentence_merged_and_no_cjk_gaps(reader: DoclingReader, name: str, mime: str) -> None:
    doc = await _read(reader, name, mime)
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert len(tables) == 1, _summary(doc)
    assert len(tables[0].table) == 7
    assert all(len(row) == 3 for row in tables[0].table)
    whole = "借閱資料逾期未還者，自逾期次日起停止借閱權利，停權天數與逾期天數相同；逾期超過三十天者，由管理小組以書面通知，並於公告欄張貼提醒，通知後十日內仍未歸還者，依遺失處理並照價賠償。"
    assert any(whole in b.text for b in doc.blocks if b.kind == "paragraph"), _summary(doc)
    for b in doc.blocks:
        texts = [cell for row in b.table for cell in row] if b.kind == "table" else [b.text]
        assert not any(_CJK_GAP.search(t) for t in texts), b.text
    assert any("Python 3.11" in b.text for b in doc.blocks)


async def test_pdf_pages_and_stats(reader: DoclingReader) -> None:
    doc = await _read(reader, "rules.pdf", "application/pdf")
    [table] = [b for b in doc.blocks if b.kind == "table"]
    assert (table.page_start, table.page_end) == (2, 3)
    assert [p.page for p in doc.pages] == [1, 2, 3]
    assert [p.table_cols for p in doc.pages] == [(), (3,), (3,)]
    assert not any("第 1 頁" in b.text for b in doc.blocks), "頁尾頁碼不該輸出"
    assert doc.reader.startswith("docling/")


async def test_broken_pdf_is_read_error(reader: DoclingReader) -> None:
    with pytest.raises(ReadError):
        await reader.read(b"%PDF-1.4 broken", "application/pdf", "broken.pdf")


async def test_service_returns_same_as_direct_call(reader: DoclingReader) -> None:
    from dev.ingest.service import create_app

    app = create_app(reader, DEFAULT_POST)
    client = HttpReader("http://reader.test", client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))
    for name, mime in FILES:
        direct = await _read(reader, name, mime)
        assert await client.read((DATA / name).read_bytes(), mime, name) == direct
    with pytest.raises(ReadError):
        await client.read(b"%PDF-1.4 broken", "application/pdf", "broken.pdf")
