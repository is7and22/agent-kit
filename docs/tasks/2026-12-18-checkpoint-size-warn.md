---
type: ticket
status: closed
session: backend-ak-cp-size
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T09:38:48
closed_at: 2026-12-18T09:47:16
closed_sha: f21d55a
---
# checkpointer：單次寫入超過門檻時記警告

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra/dev/infra/checkpointer.py`（包一層 saver，量每次寫入的序列化大小）、`autoconfigure` 的環境變數表、`infra/README.md`；不改其他子套件
契約：不適用（kit 內程式庫，沒有 HTTP 端點）
對應：賦能（使用者看不到：大資料被放進 state 時，功能照常而 checkpoint 表越長越大、每步變慢，這條讓它在 log 看得到）
風險：低（只加 log，不改寫入行為；門檻沒設時用預設值）
authorized: 「可以，兩層都做」（2026-12-18，使用者對協調 mini-16 (3)；回答「規則寫進技術架構，並另派 agent-kit 單加 checkpoint 大小警告」）

## 一句話

LangGraph 每一步都把整個 state 寫進 checkpoint。會隨輸入量成長或單筆很大的資料（批次項目全文、檢索回來的原文段落、工具回傳的大筆資料）應該放儲存層，state 只放引用。違反時不會有任何錯誤，所以在 checkpointer 加一道量測：單次寫入的序列化大小超過門檻就記一筆 warning。

## 這一步要改

1. `open_postgres_checkpointer` 回傳的 saver 包一層（或子類別），在 `aput`／`aput_writes` 量序列化後的位元組數；超過門檻記 warning，帶 thread_id、checkpoint_ns、節點名（拿得到的話）、大小、門檻
2. 門檻參數 `warn_bytes`，預設 256 KiB；`0` 代表關閉。環境變數 `CHECKPOINT_WARN_BYTES`，加進 `autoconfigure` 的表
3. 量測用 saver 本來就會產生的序列化結果，不另外再序列化一次；做不到就停下來回報，附兩種做法的成本
4. README：說明這道警告在防什麼、怎麼調門檻、看到警告該怎麼改（大資料放儲存層，state 放 id）

## 最容易漏的地方

- 只包了 `aput` 沒包 `aput_writes`：平行分支的寫入走後者，大資料在 `Send` 展開時最常出現，漏了就看不到。不會有錯誤訊息
- 量測自己丟例外而拖垮寫入：量測失敗要吞掉並記 debug，不能讓 checkpoint 寫不進去
- 用 `len(str(state))` 估：中文與 bytes 差很多，要量實際寫入的位元組

## 不要做

- 不擋寫入、不截斷 state，只記 log
- 不改 checkpoint 表結構
- 發現 LangGraph 的 saver 介面包不起來，停下來回報

實際路徑：組裝根 `autoconfigure()` → `open_postgres_checkpointer(warn_bytes=…)` → 圖每一步寫 checkpoint → 超過門檻記 warning
寫入端：checkpointer 本身（log），沒有新的資料寫入
驗收分派：執行者自驗
手冊：不適用（理由：kit 程式庫，README 即說明）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：一張兩節點的小圖，state 放一個 300 KiB 的字串，門檻 256 KiB，記到 warning 且內容含大小與門檻；放 200 KiB 不記
2. 測試：用 `Send` 平行展開的圖，大資料只出現在分支寫入時也記得到（驗 `aput_writes` 有包到）
3. 測試：量測函式被 monkeypatch 成丟例外時，checkpoint 照樣寫入成功
4. `warn_bytes=0` 不記任何 warning
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定。
技術 skill：`python-expert`

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 09:38 session-window：派出 backend-ak-cp-size
- 09:40 backend-ak-cp-size：開工。暫定：python-expert skill 在本機 Skill 清單找不到，照項目既有寫法與 CI 檢查（pytest、mypy、import-linter、pre-commit）
- 09:44 backend-ak-cp-size：做完。`SizeWarningPostgresSaver`（`AsyncPostgresSaver` 子類別）在 `_dump_blobs`、`_dump_writes` 量 saver 產生的 bytes，checkpoint 表 JSONB 欄（內聯短值與 metadata）由連線池 `configure` 掛的 psycopg JSON dumps 量，都不另外序列化；`aput` 與 `aput_writes` 都量，超過 `warn_bytes` 記 warning（大小、門檻、thread_id、checkpoint_ns、node、最大通道）。`CHECKPOINT_WARN_BYTES` 進 `autoconfigure`，預設 262144，`0` 關閉。驗收 1–4 在 `infra/tests/test_infra_checkpointer_size.py`；反向檢查：拿掉 writes 量測 Send 測試轉紅，拿掉 JSONB 量測大 state 測試轉紅。改到既有 `test_infra_autoconfig.py` 一條斷言（checkpointer 參數多了 `warn_bytes`）。3.11、3.14 各 1082 passed，mypy、import-linter、pre-commit 綠。中途協調裝好 python-expert，已照 do-confirm 把公開建構子的 `conn: Any` 收窄
- 09:44 backend-ak-cp-size：diff 審查：風險低，不開
- 09:47 session-window：結案 backend-ak-cp-size @ f21d55a
