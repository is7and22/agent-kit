"""追查報告的假題集環境：`dev-ingest-trace --setup trace_fixture:setup`。內容全是虛構的。

刻意安排四種情形各至少兩題（k=3）：

- read：原文有、讀檔結果漏掉的段落（模擬掃描頁 OCR 漏字）
- chunk：一段長文被切成兩段，引文橫跨切點（切段上限 60 字、不重疊）
- retrieve：引文所在的段存在，但問句和兩則公告字面更像，排第 4 名（k+1）
- hit：問句和引文字面相近
"""

from __future__ import annotations

from ingest_fakes import FakeEmbedder

from dev.ingest import Entry, HeadingChunker, InMemoryChunkStore, Indexer, ParsedDocument, Retriever, TextReader
from dev.ingest.trace import TraceSetup

# 原文：讀檔前的樣子。追查判 read 時比的是讀檔結果，所以這裡只給人看，不進入庫
ORIGINAL_RULES = """\
## 開放時間

本室每日上午九點開放，晚上九點關閉，週一休館。

## 借閱證

借閱證遺失應於三日內向管理小組申請補發，補發費用為五十元。

## 館內規範

館內禁止飲食，飲水須使用有蓋容器。

## 逾期處理

借閱資料逾期未還者自逾期次日起停止借閱權利，停權天數與逾期天數相同。逾期超過三十天者由管理小組以書面通知並於公告欄張貼提醒。通知後十日內仍未歸還者依遺失處理並照價賠償。

## 研討空間

研討空間採線上登記，每次最多使用兩小時，須於使用前一日完成登記。
"""

# 讀檔結果：「借閱證」「館內規範」兩節的內文漏了
READ_RULES = ORIGINAL_RULES.replace("借閱證遺失應於三日內向管理小組申請補發，補發費用為五十元。", "").replace(
    "館內禁止飲食，飲水須使用有蓋容器。", ""
)

NOTICES = {
    "notice-a": "討論室公告：討論室開放時間每日上午十點，討論室使用時間與登記方式另行公告。",
    "notice-b": "討論室公告：討論室使用時間延長，討論室開放時間逢假日調整，討論室登記方式不變。",
}

K = 3


async def setup() -> TraceSetup:
    store, embedder = InMemoryChunkStore(), FakeEmbedder()
    indexer = Indexer(store, embedder, chunker=HeadingChunker(max_chars=60, overlap_sentences=0))
    rules: ParsedDocument = await TextReader().read(READ_RULES.encode(), "text/markdown", "rules.md")
    await indexer.index(Entry(id="rules", title="使用規章", source="kb", source_hash="1"), rules)
    for entry_id, text in NOTICES.items():
        await indexer.index(Entry(id=entry_id, title="公告", source="kb", source_hash="1"), text)
    outputs: dict[str, ParsedDocument | str] = {"rules": rules, **NOTICES}
    return TraceSetup(reader_outputs=outputs, store=store, retriever=Retriever(store, embedder), visible=lambda c: True)
