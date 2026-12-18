from __future__ import annotations

from dev.ingest import Block, Chunk, HeadingChunker, ParsedDocument, RuleChunkQC
from dev.ingest.model import heading_prefix


def _doc(*blocks: Block) -> ParsedDocument:
    return ParsedDocument(source_id="s", mime="application/pdf", blocks=blocks)


def test_chunks_start_with_heading_path_and_follow_levels() -> None:
    doc = _doc(
        Block(kind="heading", text="一、總則", level=2),
        Block(kind="heading", text="（一）目的", level=3),
        Block(kind="paragraph", text="說明目的。", page_start=1, page_end=1),
        Block(kind="heading", text="二、借閱", level=2),
        Block(kind="paragraph", text="借期七天。", page_start=2, page_end=2),
    )
    chunks = HeadingChunker().split("e1", "規章", doc)
    assert [c.heading_path for c in chunks] == [("規章", "一、總則", "（一）目的"), ("規章", "二、借閱")]
    assert chunks[0].text == "規章 > 一、總則 > （一）目的\n說明目的。"
    assert [c.id for c in chunks] == ["e1#0", "e1#1"]
    assert chunks[1].page_start == 2


def test_long_section_splits_by_sentence_with_overlap_and_respects_limit() -> None:
    sentences = [f"第{i}句的內容寫在這裡。" for i in range(20)]
    chunker = HeadingChunker(max_chars=60, overlap_sentences=1)
    chunks = chunker.split("e1", "標題", _doc(Block(kind="paragraph", text="".join(sentences))))
    assert len(chunks) > 2
    assert all(len(c.text) <= 60 for c in chunks)
    # 下一段開頭是上一段最後一句
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        last = prev.body.strip().split("。")[-2] + "。"
        assert nxt.body.startswith(last)
    joined = "".join(c.body for c in chunks)
    assert all(s in joined for s in sentences)


def test_table_is_one_chunk_or_split_by_rows_with_header_repeated() -> None:
    rows = [["情形", "處理", "天數"]] + [[f"情形{i}", "書面通知", f"{i}天"] for i in range(30)]
    table = Block.of_table(rows, page_start=2, page_end=3)
    small = HeadingChunker(max_chars=10_000).split("e1", "", _doc(table))
    assert len(small) == 1
    parts = HeadingChunker(max_chars=120).split("e1", "", _doc(table))
    assert len(parts) > 1
    assert all(p.body.startswith("情形 | 處理 | 天數\n") for p in parts)
    assert all(len(p.text) <= 120 for p in parts)
    body_rows = [line for p in parts for line in p.body.splitlines()[1:]]
    assert body_rows == [" | ".join(r) for r in rows[1:]]


def test_table_row_longer_than_limit_is_cut_with_header() -> None:
    rows = [["欄一", "欄二"], ["短", "短"], ["".join(f"第{i}字" for i in range(100)), "x"]]
    parts = HeadingChunker(max_chars=100).split("e1", "", _doc(Block.of_table(rows)))
    assert all(len(p.text) <= 100 for p in parts)
    assert all(p.body.startswith("欄一 | 欄二\n") for p in parts)
    assert RuleChunkQC(max_chars=100).check(parts).passed


def test_plain_text_entry_uses_title_as_path() -> None:
    chunks = HeadingChunker().split("faq-1", "怎麼續借", "到期前可續借一次。\n\n續借期間同樣為二十一天。")
    assert len(chunks) == 1
    assert chunks[0].heading_path == ("怎麼續借",)
    assert chunks[0].body == "到期前可續借一次。\n續借期間同樣為二十一天。"


def test_heading_without_body_makes_no_chunk() -> None:
    doc = _doc(Block(kind="heading", text="一、總則", level=2), Block(kind="heading", text="二、借閱", level=2), Block(kind="paragraph", text="內容。"))
    assert [c.heading_path for c in HeadingChunker().split("e", "", doc)] == [("二、借閱",)]


def _chunk(seq: int, body: str, path: tuple[str, ...] = ("t",)) -> Chunk:
    return Chunk(entry_id="e", seq=seq, text=heading_prefix(path) + body, heading_path=path, page_start=None, page_end=None, chunker_version="v")


def test_qc_passes_normal_chunks() -> None:
    assert RuleChunkQC().check([_chunk(0, "甲。"), _chunk(1, "乙。")]).passed


def test_qc_reasons() -> None:
    check = RuleChunkQC(max_chars=20, min_body_chars=2).check(
        [_chunk(0, ""), _chunk(1, "重複的段"), _chunk(2, "重複的段"), _chunk(3, "很長" * 20), _chunk(4, "短")]
    )
    assert not check.passed
    text = "\n".join(check.reasons)
    assert "第 0 段只有標題" in text
    assert "重複段 2 次" in text
    assert "第 3 段過長" in text
    assert "第 4 段過短" in text


def test_qc_allows_same_body_under_different_headings() -> None:
    assert RuleChunkQC().check([_chunk(0, "本條刪除。", ("t", "第一條")), _chunk(1, "本條刪除。", ("t", "第二條"))]).passed


def test_qc_rejects_no_chunks() -> None:
    assert RuleChunkQC().check([]).reasons == ("沒有任何段",)
