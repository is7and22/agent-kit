from __future__ import annotations

import pytest

from dev.ingest import Block, CjkSpaces, CrossPageMerge, HeadingLevels, ParsedDocument, strip_cjk_gaps


def _doc(*blocks: Block) -> ParsedDocument:
    return ParsedDocument(source_id="s", mime="application/pdf", blocks=blocks)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("讓使用者 有共同遵循", "讓使用者有共同遵循"),
        ("借期為七\n天，不得續借", "借期為七天，不得續借"),
        ("提醒， 通知後", "提醒，通知後"),
        ("Python 3.11 程式設計", "Python 3.11 程式設計"),
        ("入門書 Python 3.11", "入門書 Python 3.11"),
        ("版本 2 與版本 3", "版本 2 與版本 3"),
        ("Wi-Fi 區", "Wi-Fi 區"),
    ],
)
def test_strip_cjk_gaps_only_between_two_cjk_chars(raw: str, expected: str) -> None:
    assert strip_cjk_gaps(raw) == expected


def test_cjk_spaces_also_cleans_table_cells() -> None:
    doc = CjkSpaces().run(_doc(Block.of_table([["情 形", "A B"]], page_start=1, page_end=1)))
    assert doc.blocks[0].table == (("情形", "A B"),)
    assert doc.blocks[0].text == "情形 | A B"


def test_cross_page_table_with_same_columns_merges_and_drops_repeated_header() -> None:
    header = ["甲", "乙", "丙"]
    doc = CrossPageMerge().run(
        _doc(
            Block.of_table([header, ["1", "2", "3"]], page_start=2, page_end=2),
            Block.of_table([header, ["4", "5", "6"]], page_start=3, page_end=3),
        )
    )
    assert len(doc.blocks) == 1
    assert doc.blocks[0].table == (tuple(header), ("1", "2", "3"), ("4", "5", "6"))
    assert (doc.blocks[0].page_start, doc.blocks[0].page_end) == (2, 3)


def test_cross_page_tables_with_different_columns_stay_apart() -> None:
    doc = CrossPageMerge().run(
        _doc(
            Block.of_table([["a", "b", "c"]], page_start=2, page_end=2),
            Block.of_table([["d", "e"]], page_start=3, page_end=3),
        )
    )
    assert len(doc.blocks) == 2


def test_cross_page_sentence_merges_when_page_ends_mid_sentence() -> None:
    doc = CrossPageMerge().run(
        _doc(
            Block(kind="paragraph", text="逾期超過三十天者，由小組以書面通知，", page_start=1, page_end=1),
            Block(kind="paragraph", text="通知後十日內仍未歸還者，依遺失處理。", page_start=2, page_end=2),
        )
    )
    assert [b.text for b in doc.blocks] == ["逾期超過三十天者，由小組以書面通知，通知後十日內仍未歸還者，依遺失處理。"]
    assert doc.blocks[0].page_end == 2


@pytest.mark.parametrize(
    ("first", "second_kind"),
    [
        ("這一句已經結束。", "paragraph"),  # 上頁句子已經結束
        ("這一句還沒結束，", "heading"),  # 下頁開頭是標題
    ],
)
def test_cross_page_paragraph_not_merged(first: str, second_kind: str) -> None:
    doc = CrossPageMerge().run(
        _doc(
            Block(kind="paragraph", text=first, page_start=1, page_end=1),
            Block(kind=second_kind, text="三、附則", page_start=2, page_end=2),  # type: ignore[arg-type]
        )
    )
    assert len(doc.blocks) == 2


def test_same_page_paragraphs_never_merge() -> None:
    doc = CrossPageMerge().run(
        _doc(
            Block(kind="paragraph", text="沒有句號", page_start=1, page_end=1),
            Block(kind="paragraph", text="同一頁的下一段", page_start=1, page_end=1),
        )
    )
    assert len(doc.blocks) == 2


def test_heading_levels_rebuilt_from_numbering() -> None:
    flat = [
        Block(kind="heading", text="範例規章", level=1),
        Block(kind="heading", text="一、總則", level=1),
        Block(kind="heading", text="（一）目的", level=1),
        Block(kind="paragraph", text="1. 一般圖書"),  # Docling 認成清單項的短行
        Block(kind="paragraph", text="1. 每人每次最多借閱五冊，借期為二十一天。"),  # 句子，不是標題
        Block(kind="heading", text="(二) 適用範圍", level=1),
        Block(kind="heading", text="二、借閱", level=1),
    ]
    doc = HeadingLevels().run(_doc(*flat))
    assert [(b.kind, b.level) for b in doc.blocks] == [
        ("heading", 1),
        ("heading", 2),
        ("heading", 3),
        ("heading", 4),
        ("paragraph", 0),
        ("heading", 3),
        ("heading", 2),
    ]


def test_heading_levels_skip_unused_styles() -> None:
    doc = HeadingLevels().run(_doc(Block(kind="heading", text="（一）甲", level=1), Block(kind="heading", text="1. 乙", level=1)))
    assert [b.level for b in doc.blocks] == [2, 3]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("（三）其他經核准者；", "二、借閱規定"),  # 下頁開頭是還沒升成標題的編號短行
        ("1. 一般規定", "本規定適用於全體讀者。"),  # 上頁最後是編號短行
    ],
)
def test_cross_page_does_not_swallow_numbered_heading_lines(first: str, second: str) -> None:
    from dev.ingest import DEFAULT_POST, run_all

    doc = run_all(
        _doc(
            Block(kind="paragraph", text=first, page_start=1, page_end=1),
            Block(kind="paragraph", text=second, page_start=2, page_end=2),
        ),
        DEFAULT_POST,
    )
    assert [b.text for b in doc.blocks] == [first, second]
