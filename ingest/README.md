# dev-ingest

一份檔案進來，讀成有標題階層、段落、表格、頁碼的結構化文字；切成帶標題路徑的段，算向量（同一段文字、同一個模型不重算），和條目在同一個交易裡整組換掉；來源消失的條目下架；查詢時依項目傳入的可見條件檢索。評估題沒命中時，報告每題錯在讀檔、切段還是檢索。

項目只寫設定與條目表，不再各寫一套。

## 依賴與安裝

不依賴其他子套件（`.importlinter` 的 `ingest-deps` 只允許往 `dev-contracts`、`dev-eval`、`dev-infra`，目前都沒用到）。基本安裝只帶 `httpx`，不帶 torch。

| 安裝 | 給誰 | 內容 |
|---|---|---|
| `dev-ingest` | 項目的後台 | 資料模型、後處理、切段、品質檢查、入庫流程、檢索、記憶體實作、`HttpReader`、追查報告 |
| `dev-ingest[postgres]` | 項目的後台 | `PostgresChunkStore`（psycopg 3，要 pgvector 擴充） |
| `dev-ingest[service]` | 讀檔服務 | `create_app`（Starlette） |
| `dev-ingest[docling]` | 讀檔服務 | `DoclingReader`（Docling 加 RapidOCR，約 1.2 GB；模型另約 500 MB） |

`DoclingReader`、`PostgresChunkStore`、`create_app` 要從各自的模組 import（`dev.ingest.docling_reader`、`dev.ingest.postgres`、`dev.ingest.service`），`import dev.ingest` 不會帶進選用安裝的套件（`.importlinter` 的 `ingest-heavy-deps-isolated` 守著）。

## 三塊的分工

| 塊 | 負責 | 不負責 |
|---|---|---|
| 讀檔服務（獨立行程，無狀態） | 檔案進、`ParsedDocument` 出 | 存任何東西、查資料庫、知道條目 |
| 本子套件的入庫與檢索 | 切段、補標題路徑、品質檢查、沿用或算向量、寫切塊、刪除同步、檢索 | 判斷誰看得到什麼（項目傳入條件）、條目狀態 |
| 項目 | 收檔、存原檔、呼叫讀檔服務、解析統計檢查與轉人工、建條目、決定狀態與可見範圍 | — |

讀檔服務與入庫分開：讀檔依賴大、會遇到壞檔與逾時，壞了不拖垮後台；換讀檔工具項目不動。入庫與條目同庫同交易：條目一下架，切塊跟著不可見。

實際路徑：項目收檔 → `HttpReader` 呼叫讀檔服務拿 `ParsedDocument` → 項目看 `pages` 統計決定要不要轉人工、建條目 → `Indexer.index(entry, doc, conn)` 在項目的交易裡換切塊 → 查詢時 `Retriever.search(query, k, visible=...)`。

寫入端：切塊表只由 `Indexer.index` 與 `Indexer.sync_deletions` 寫；向量快取只由 `Indexer.index` 寫。

## 資料模型

| 實體 | 欄位 |
|---|---|
| `ParsedDocument` | source_id、mime、blocks、pages、reader（實作名與版本，例 `docling/2.159.1`） |
| `Block` | kind（heading／paragraph／table）、level（標題階層，1 最淺）、text（表格是逐列 `a \| b \| c`）、table（列與欄）、page_start、page_end（沒有頁的格式是 `null`） |
| `PageStats` | page、chars、ocr_used、ocr_confidence（沒跑 OCR 是 `null`）、table_count、table_cols |
| `Chunk` | entry_id、seq、text（第一行是標題路徑）、heading_path、page_start、page_end、chunker_version、text_hash、embed_model、embedding；`id` 是 `entry_id#seq` |
| `ChunkCheck` | passed、reasons |
| `Entry` | id、title、source（刪除同步的範圍）、source_hash（項目算，例：原檔雜湊） |
| `MissTrace` | question_id、question、gold_entry_id、evidence、stage、parsed_hit、chunk_ids_containing、retrieved |

## 介面

| 部分 | 介面 | 預設實作 |
|---|---|---|
| 讀檔 | `DocumentReader.read(data, mime, source_id) -> ParsedDocument`（async）；檔案的問題丟 `ReadError` | `DoclingReader`：每頁跑版面辨識，沒有文字層的區域接 RapidOCR；頁首頁尾不輸出；`artifacts_path` 指模型目錄。`TextReader`：txt 與 md，給測試與純文字 |
| 低信心頁 | `PageFallback.read(page_image: bytes) -> list[Block]` | 無。注入後 OCR 信心低於 `fallback_below` 的頁改用它讀；沒注入只記在 `PageStats` |
| 後處理 | `PostProcessor.run(doc) -> doc`，`run_all(doc, steps)` 串多個 | `DEFAULT_POST` = `CjkSpaces`（只刪兩個中文字之間的空白）、`CrossPageMerge`（跨頁的同欄數表格合一張並去掉重複表頭；上頁末段沒有句末標點、下頁開頭是段落就接起來，任一邊是編號短行就不接）、`HeadingLevels`（依「第一章」「一、」「（一）」「1.」「(1)」重建標題階層；短的編號段落升成標題） |
| 讀檔服務 | `create_app(reader, post) -> ASGI app`；`HttpReader(base_url)` 實作 `DocumentReader` | 見下面「讀檔服務」 |
| 切段 | `Chunker.split(entry_id, title, doc_or_text) -> list[Chunk]` | `HeadingChunker(max_chars, overlap_sentences, version)`：依標題切，段內超過上限依句子切，同一節切多段時重疊幾句；上限含標題路徑那一行；表格整張一段，超過上限依列切並每段重複表頭（一列本身就超過上限時依字數硬切）；純文字條目（`str`）空行分段 |
| 品質檢查 | `ChunkQC.check(chunks) -> ChunkCheck` | `RuleChunkQC(max_chars, min_body_chars)`：沒有任何段、空段、只有標題、超過上限、同條目內重複段（標題路徑加內文都一樣）、過短。`Indexer` 沒給 `qc` 時，上限跟著 `HeadingChunker.max_chars` |
| 向量 | `Embedder`：`model`、`embed(texts)`、`embed_query(text)` | `LangChainEmbedder(embeddings, model=...)` 包 LangChain `Embeddings`（不 import LangChain，只要有 `aembed_documents`、`aembed_query`） |
| 儲存 | `ChunkStore`：`replace`、`entry_state`、`cached_vectors`、`save_vectors`、`delete_entries`、`list_entry_ids`、`entry_chunks`、`search` | `InMemoryChunkStore`；`PostgresChunkStore`（`open_postgres_chunk_store(url, schema=, table=, dimensions=)`） |
| 入庫 | `Indexer(store, embedder, chunker=, qc=, batch_size=).index(entry, doc_or_text, conn=None) -> IndexResult` | 見「入庫流程」 |
| 刪除同步 | `Indexer.sync_deletions(source, current_ids, conn=None) -> list[str]` | 全量比對，回傳消失的 id 並刪它們的切塊；項目拿回傳值去下架條目。只跑增量時不要呼叫。回傳只含曾經入庫成功的條目：第一次就被品質檢查拒絕、從沒有切塊的條目不在裡面，項目自己比對條目表 |
| 檢索 | `Retriever(store, embedder).search(query, k, *, visible, per_entry=False, neighbors=0)` | 向量近鄰（cosine）；只比同一個 `embed_model` 的切塊；`per_entry` 每條目留最像的一段；`neighbors` 補前後段（切段有重疊句時，重疊的那幾句會出現兩次） |
| 未命中題追查 | `trace_misses(questions, reader_outputs, store, retriever, k, *, visible, overlap=0.9)`（async iterator）；命令列 `dev-ingest-trace` | 見「未命中題追查」 |

單子原本寫的介面有幾處不同：`ChunkStore.replace` 多收 `state`（入庫狀態，判斷下次要不要跳過）與 `conn`；多了 `entry_state`、`save_vectors`、`entry_chunks` 三個方法（跳過判斷、每批存快取、追查與補前後段要用）；`trace_misses` 是 async 並多收 `visible`（檢索一定要有可見條件）。

### 可見條件

`visible` 是必填、沒有預設值：忘了傳就查到下架條目，所以呼叫時直接 `TypeError`。

- 記憶體實作：函式 `(Chunk) -> bool`
- Postgres 實作：`SqlVisibility(condition, params)`，一段 SQL 布林式，切塊表別名 `c`，參數用 `%s`

```python
SqlVisibility(
    "EXISTS (SELECT 1 FROM kb.items i WHERE i.id = c.entry_id AND i.status = %s)",
    ("published",),
)
```

給錯種類丟 `TypeError`。全部可見寫 `SqlVisibility("TRUE")` 或 `lambda c: True`，要明寫。

## 入庫流程

1. 條目的入庫狀態（來源、`source_hash`、`chunker_version`、`embed_model`）和上次一樣就跳過（`skipped`）。換切法或換向量模型都會整組重做
2. 切段 → 品質檢查。不過就什麼都不寫、舊切塊原樣留著，回 `rejected` 與原因（也記一行 warning）
3. 用 `(text_hash, embed_model)` 查向量快取，只算缺的；每批算完先存快取（不跟著項目的交易），中途失敗重跑接著算
4. 在 `conn` 的交易裡刪掉該條目的舊切塊、寫新切塊、更新入庫狀態。中途失敗整組不變；項目的交易回滾，切塊也回滾。`conn` 一定要已經在交易裡（先 `async with conn.transaction():`），沒開交易的連線直接丟 `ValueError`：不然切塊會自己 commit，和條目不同交易

`IndexResult` 帶 `computed`（這次送去算的段數）與 `reused`（沿用快取的段數）。

## 最小用法

文字條目（例：問答集一題一條）：

```python
from dev.ingest import Entry, Indexer, LangChainEmbedder, Retriever
from dev.ingest.postgres import open_postgres_chunk_store
from dev.ingest import SqlVisibility

embedder = LangChainEmbedder(embeddings, model="bge-m3@1024")   # embeddings 由項目注入
async with open_postgres_chunk_store(url, schema="kb", table="kb_chunks", dimensions=1024) as store:
    indexer = Indexer(store, embedder)
    async with await psycopg.AsyncConnection.connect(url) as conn, conn.transaction():
        await save_item(conn, item)                              # 項目自己的條目表
        await indexer.index(Entry(id=item.id, title=item.question, source="faq", source_hash=item.hash), item.answer, conn=conn)

    hits = await Retriever(store, embedder).search(
        "怎麼續借", 5, visible=SqlVisibility("EXISTS (SELECT 1 FROM kb.items i WHERE i.id = c.entry_id AND i.status = %s)", ("published",)),
    )
```

檔案：

```python
from dev.ingest import HttpReader

doc = await HttpReader("http://reader:8080").read(data, "application/pdf", source_id=file_id)
if any(p.ocr_used and (p.ocr_confidence or 0) < 0.6 for p in doc.pages):
    ...                                                          # 項目決定轉人工
result = await indexer.index(Entry(id=file_id, title=filename, source="files", source_hash=sha256), doc, conn=conn)
if result.status == "rejected":
    ...                                                          # result.check.reasons
```

刪除同步（全量匯入跑完後）：

```python
gone = await indexer.sync_deletions("files", current_ids=all_ids_in_source, conn=conn)
await unpublish(conn, gone)                                      # 項目下架條目
```

## Postgres 實作

`open_postgres_chunk_store(url, schema=, table=, dimensions=, setup=True)` 建三張表：`{table}`（切塊，主鍵 `entry_id, seq`）、`{table}_entries`（入庫狀態）、`{table}_vectors`（向量快取，主鍵 `text_hash, embed_model`）。`setup=True` 會 `CREATE EXTENSION IF NOT EXISTS vector` 與建表，要有權限；正式環境可由 migration 帳號跑一次，agent 用的帳號 `setup=False`。

沒建近鄰索引。資料量大時自己加 `CREATE INDEX ... USING hnsw (embedding vector_cosine_ops)`，並設 `hnsw.iterative_scan = relaxed_order`（pgvector 0.8 起），否則可見條件濾掉太多時回來的筆數會少於 k。

## 讀檔服務

```python
# reader_app.py
from dev.ingest import DEFAULT_POST
from dev.ingest.docling_reader import DoclingReader
from dev.ingest.service import create_app

app = create_app(DoclingReader(artifacts_path="/models/docling"), DEFAULT_POST, max_bytes=50 * 1024 * 1024, timeout_s=300)
```

```sh
uvicorn reader_app:app --host 0.0.0.0 --port 8080
```

| 端點 | 說明 |
|---|---|
| `POST /read` | multipart：`file`（必填）、`source_id`（選填，預設檔名）、`mime`（選填，預設上傳的 content type）。200 回 `ParsedDocument.to_dict()` 的 JSON |
| `GET /health` | `{"status": "ok", "reader": "docling/2.159.1"}` |

| 狀況 | 回應 | `HttpReader` 丟 |
|---|---|---|
| 壞檔、格式不支援、缺 `file`、multipart 壞掉 | 422 `{"error": 原因}` | `ReadError` |
| 超過大小上限 | 413 `{"error": 原因}` | `ReadError` |
| 超過逾時 | 504 `{"error": 原因}` | `ReadServiceError` |
| 連不上、其他狀態碼、回應格式不對 | — | `ReadServiceError` |

`ReadError` 是檔案的問題，重試沒用；`ReadServiceError` 是服務的問題，可以重試。逾時只是不再等，那次轉換仍在執行緒裡跑完才釋放；限制同時請求數與記憶體在部署層做。

部署範例見 `Dockerfile.example`：建映像時預載模型，執行時 `HF_HUB_OFFLINE=1`，不連外。

支援的格式：PDF、docx、pptx、xlsx、HTML、Markdown、PNG、JPEG（`DoclingReader`）；純文字與 Markdown（`TextReader`）。

## 未命中題追查

題目檔是 JSONL，一行一題：

```json
{"id": "q1", "question": "期刊可以借多久？", "gold": [{"entry_id": "rules", "evidence": "借期為七天"}]}
{"id": "q2", "question": "可以帶訪客嗎？", "gold": [{"entry_id": "rules"}]}
{"id": "q9", "question": "停車場幾點關？", "gold": [], "expect_none": true}
```

- `evidence` 是從原文逐字複製的一到數句；沒有 evidence 的 gold 只判條目層級（前 k 名有這個條目的段就算命中）
- `expect_none`：這題本來就不該有答案；沒有 gold 又沒標它是格式錯誤
- 格式定義在本子套件（`dev.ingest.trace.Question`），`dev.eval` 沒有這種題集
- gold 的 `entry_id` 不在 `reader_outputs` 裡直接丟 `ValueError`（打錯或 setup 漏給），不判成 `read`

判定順序（比對前去掉所有空白）：

| stage | 意思 | 去哪裡調 |
|---|---|---|
| `read` | 引文不在讀出的文字裡 | 讀檔：OCR、版面、低信心頁 |
| `chunk` | 在讀出的文字裡，但沒有任何一段包含它（被切斷）。跨段引文：一段含引文的最長連續片段佔引文長度達 `--overlap`（預設 0.9）才算包含 | 切段上限、重疊句數 |
| `retrieve` | 有段包含，但不在前 k 名 | 向量模型、標題路徑、問句改寫 |
| `hit` | 在前 k 名 | — |
| `expect_none` | 不該有答案的題，看 `retrieved` 的分數判斷有沒有誤命中 | 門檻 |

命令列：

```sh
dev-ingest-trace --questions q.jsonl --setup my_project.kb_trace:setup -k 5 --out misses.jsonl
```

`--setup` 指到項目的一個函式（可以是 async、不帶參數），回傳 `TraceSetup(reader_outputs, store, retriever, visible)`；`reader_outputs` 是條目 id → 讀檔結果（`ParsedDocument`）或純文字條目的原文。本子套件不知道項目的資料庫與模型，所以由項目組好交過來。

輸出一行一筆（每題每個 gold 一筆，命中的也輸出）：

| 欄位 | 內容 |
|---|---|
| `question_id`、`question` | 題目 |
| `gold_entry_id`、`evidence` | 這一筆追的 gold；`expect_none` 題是 `null` |
| `stage` | `read`／`chunk`／`retrieve`／`hit`／`expect_none` |
| `parsed_hit` | 引文在不在讀出的文字裡；沒有 evidence 時是 `null` |
| `chunk_ids_containing` | 包含引文的段 id |
| `retrieved` | 前 k 段，每段 `chunk_id`、`rank`、`score`（cosine）、`text`（前 200 字） |

只出 JSONL，給 AI 讀，沒有給人看的介面。

## 測試

基本測試用假讀檔器與假 embedder（`ingest/tests/ingest_fakes.py`），不接真實模型。

- `test_ingest_postgres.py` 要 `AGENT_KIT_TEST_PG_URL`，資料庫要能裝 pgvector 擴充（CI 用 `pgvector/pgvector` 映像），沒設就 skip
- `test_ingest_docling.py` 標 `docling` marker，真的跑 Docling 讀 `ingest/tests/data/` 的虛構規章（docx 與 PDF，`make_fixtures.py` 產生）。沒裝 Docling 就 skip：

```sh
uv pip install 'docling[rapidocr]'
HF_HUB_OFFLINE=1 uv run pytest -m docling ingest/tests
```
