"""產生測試用的虛構規章 docx 與 PDF（`ingest/tests/data/`）。內容全是虛構的。

產出的兩個小檔已入庫，平常不必跑。改內容才重產：

    uv run --with reportlab --with python-docx python ingest/tests/make_fixtures.py <中文 TrueType 字型檔>

PDF 只嵌入用到的字（子集），字型要允許嵌入（例：Noto Sans CJK、全字庫正楷體）。
PDF 的版面刻意安排：第 1 頁最後一段的句子斷在頁尾、第 2 頁接著寫完；
一張三欄表從第 2 頁底跨到第 3 頁（第 3 頁不重複表頭）；每頁頁尾有頁碼。
"""

from __future__ import annotations

import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

TITLE = "範例社區圖書室使用規章"
SECTIONS: list[tuple[str, str]] = [
    ("h", "一、總則"),
    ("h", "（一）目的"),
    ("p", "本規章說明社區圖書室的開放時間、借閱方式與違規處理，讓使用者有共同遵循的依據。"),
    ("h", "（二）適用範圍"),
    ("p", "凡持有本室借閱證的住戶，以及經住戶陪同的訪客，均適用本規章。訪客不得單獨借出館藏。"),
    ("h", "二、借閱規定"),
    ("h", "（一）借閱期限"),
    ("h", "1. 一般圖書"),
    ("p", "每人每次最多借閱五冊，借期為二十一天，到期前可續借一次，續借期間同樣為二十一天。"),
    ("h", "2. 期刊"),
    ("p", "當期期刊僅供室內閱覽，過期期刊每人每次最多借閱三冊，借期為七天，不得續借。"),
    ("h", "（二）逾期處理"),
]
# 跨頁那一句：PDF 在這裡換頁
CROSS_A = "借閱資料逾期未還者，自逾期次日起停止借閱權利，停權天數與逾期天數相同；逾期超過三十天者，由管理小組以書面通知，並於公告欄張貼提醒，"
CROSS_B = "通知後十日內仍未歸還者，依遺失處理並照價賠償。"
TABLE_TITLE = "逾期與損壞的處理方式如下表。"
TABLE = [
    ["情形", "處理方式", "停權天數"],
    ["逾期一至七天", "口頭提醒", "與逾期天數相同"],
    ["逾期八至三十天", "書面通知", "與逾期天數相同"],
    ["逾期超過三十天", "公告並書面通知", "六十天"],
    ["污損可閱讀", "登記並提醒", "不停權"],
    ["污損不可閱讀", "照價賠償", "三十天"],
    ["遺失", "照價賠償並補登", "三十天"],
]
TABLE_SPLIT = 4  # 前 4 列（含表頭）在第 2 頁，其餘在第 3 頁
TAIL: list[tuple[str, str]] = [
    ("h", "三、附則"),
    ("p", "本室提供 Python 3.11 程式設計入門書，可於 Wi-Fi 區使用筆電閱讀電子版。"),
    ("p", "本規章經管理小組會議通過後公告施行，修正時亦同。"),
]


def make_docx(path: Path) -> None:
    from docx import Document  # type: ignore[import-not-found]

    doc = Document()
    doc.add_heading(TITLE, level=0)
    for kind, text in SECTIONS:
        if kind == "h":
            level = 1 if text[1] == "、" else 2 if text.startswith("（") else 3
            doc.add_heading(text, level=level)
        else:
            doc.add_paragraph(text)
    doc.add_paragraph(CROSS_A + CROSS_B)
    doc.add_paragraph(TABLE_TITLE)
    table = doc.add_table(rows=len(TABLE), cols=3)
    for r, row in enumerate(TABLE):
        for c, cell in enumerate(row):
            table.cell(r, c).text = cell
    for kind, text in TAIL:
        if kind == "h":
            doc.add_heading(text, level=1)
        else:
            doc.add_paragraph(text)
    doc.save(str(path))


def make_pdf(path: Path, font_file: str) -> None:
    from reportlab.lib.pagesizes import A4  # type: ignore[import-not-found]
    from reportlab.pdfbase import pdfmetrics  # type: ignore[import-not-found]
    from reportlab.pdfbase.ttfonts import TTFont  # type: ignore[import-not-found]
    from reportlab.pdfgen import canvas  # type: ignore[import-not-found]

    pdfmetrics.registerFont(TTFont("CJK", font_file))
    width, height = A4
    left, line_chars = 72, 30
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(TITLE)
    page = 1
    y = height - 80

    def footer() -> None:
        c.setFont("CJK", 9)
        c.drawCentredString(width / 2, 40, f"第 {page} 頁")

    def new_page() -> None:
        nonlocal page, y
        footer()
        c.showPage()
        page += 1
        y = height - 80

    def heading(text: str, size: int) -> None:
        nonlocal y
        c.setFont("CJK", size)
        c.drawString(left, y, text)
        y -= size + 14

    def paragraph(text: str) -> None:
        nonlocal y
        c.setFont("CJK", 12)
        for i in range(0, len(text), line_chars):
            c.drawString(left, y, text[i : i + line_chars])
            y -= 18
        y -= 10

    heading(TITLE, 20)
    for kind, text in SECTIONS:
        if kind == "h":
            heading(text, 15 if text[1] == "、" else 13)
        else:
            paragraph(text)
    # 讓跨頁句子的前半段落在第 1 頁最底下
    y = 150
    paragraph(CROSS_A)
    new_page()
    paragraph(CROSS_B)
    paragraph(TABLE_TITLE)
    y = 200

    def table_rows(rows: list[list[str]]) -> None:
        nonlocal y
        col_w = [140, 160, 140]
        row_h = 24
        top = y + row_h - 6
        c.setFont("CJK", 11)
        for row in rows:
            x = left
            for w, cell in zip(col_w, row, strict=True):
                c.drawString(x + 6, y, cell)
                x += w
            y -= row_h
        bottom = y + row_h - 6
        # 格線
        x = left
        xs = [left]
        for w in col_w:
            x += w
            xs.append(x)
        for i in range(len(rows) + 1):
            yy = top - i * row_h
            c.line(left, yy, xs[-1], yy)
        for xx in xs:
            c.line(xx, top, xx, bottom - row_h + row_h)
        y -= 10

    table_rows(TABLE[:TABLE_SPLIT])
    new_page()
    table_rows(TABLE[TABLE_SPLIT:])
    for kind, text in TAIL:
        if kind == "h":
            heading(text, 15)
        else:
            paragraph(text)
    footer()
    c.save()


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("用法：make_fixtures.py <中文 TrueType 字型檔>")
    DATA.mkdir(exist_ok=True)
    make_docx(DATA / "rules.docx")
    make_pdf(DATA / "rules.pdf", sys.argv[1])
    print("寫好", DATA / "rules.docx", DATA / "rules.pdf")


if __name__ == "__main__":
    main()
