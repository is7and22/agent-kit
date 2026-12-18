---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-record-detail
dispatched_at: 2026-12-18T17:30:55
closed_at: 2026-12-18T17:40:47
closed_sha: b76af18
---
# 紀錄加代理自訂明細欄位；AG-UI 使用者訊息的附檔交給 agent、不進提問

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`record`（`dev.record` 的 `Answer`、`TurnRecording` 對應欄位、postgres 的欄位與遷移、讀取）、`chat`（`dev.chat.record_part.submit_record_part`、`dev.chat.core` 合併寫入、`dev.chat.agui` 取使用者訊息處），README 對應段落與測試
契約：不適用（kit 內部介面；消費端的 OpenAPI 由各項目自己寫）
對應：賦能（使用者看不到：agent 能把自己的結構化結果存進同一筆紀錄，對話附檔能交到 agent 手上）
讀取：消費端用 `submit_record_part(detail=...)` 交出、從 `RecordStore` 讀回 `Answer.detail`；附檔從這一輪的輸入取得（介面由執行端定，寫進 README）
風險：中（改紀錄表結構與對話入口的取訊息邏輯，三個入口都會經過）
舊版 app 相容：不適用（kit；新欄位可為空，舊紀錄讀回 `detail=None`）
authorized: 「通用紀錄加代理自訂明細欄位」（2026-12-18，使用者對協調 mini-16 (3)；問：通用紀錄放不下某個 agent 的結構化結果，要加通用的代理自訂明細欄位，還是由項目另開表）
authorized: 「剛好可以擴充 ai 對話的 ui 元件.讓可以支持檔案上傳」（2026-12-18，使用者對協調 mini-16 (3)）
協調解讀（可駁回）：明細是一個 JSON object，格式由各 agent 自己定，kit 不解讀內容；附檔是 AG-UI 1.0.5 使用者訊息 content 陣列裡的 document 類內容。

## 一句話

紀錄 `answers` 加一個可為空的 `detail`（jsonb），由 agent 用 `submit_record_part(detail=...)` 交出、讀取時帶回；AG-UI 使用者訊息的 content 是陣列時，文字部分才是提問，document 類附檔另外交給 agent，不再整段 `json.dumps` 進提問與紀錄。

## 資訊與規則

1. `Answer.detail: dict[str, Any] | None`，預設 None；postgres 照 `evidence`、`clarify` 的做法 `ADD COLUMN IF NOT EXISTS detail jsonb`，寫入後不能改（沿用既有觸發器）
2. `submit_record_part(detail=...)`：必須是 JSON 可序列化的 mapping，不合法丟 `TypeError`／`ValueError`（同其他參數的做法）；同一輪交兩次以後交的為準（同 role 的規則）
3. kit 不驗明細的內容格式；README 寫明格式由 agent 自訂、建議在 agent 自己的宣告或契約裡寫
4. `_last_user_message`（`dev/chat/agui.py:890`）：content 是字串照舊；是陣列時，提問＝所有文字部分依序接起來；document 類部分（base64 或 url、mimeType、filename）收成附檔清單交給這一輪的 agent，不進提問、不進紀錄的 `question`、不送進模型呼叫，除非 agent 自己送
5. 附檔怎麼交給 agent（graph 的輸入鍵、config、或 record_part 之外的取用函式）由執行端定，三個入口（copilot router、MCP、`run_turn`）行為一致；MCP 沒有附檔就是空清單
6. 實測依據（消費端盤點）：目前陣列被 `json.dumps` 成字串，base64 進了改寫問題的模型呼叫與紀錄的 `question`（約 2.5 千字）

## 最容易漏的地方

- 只改 copilot router 那條：MCP 與 `run_turn` 也組 `question`，漏了就三個入口行為不同，不會有錯誤訊息
- 讀取端：`RecordStore` 的清單與明細查詢、`Answer` 的序列化要帶回 `detail`，只改寫入就是有寫沒讀
- 遷移：既有資料庫要能直接升（`ADD COLUMN IF NOT EXISTS`），不必重建

實際路徑：AG-UI 請求 → `dev.chat.agui` 取使用者訊息（文字、附檔）→ agent 節點 → `submit_record_part(detail=...)` → `dev.chat.core` 整輪結束寫 `answers`
寫入端：`answers.detail` 由 `dev.chat.core` 合併 record part 後寫一次；附檔清單由 `dev.chat.agui` 產生
驗收分派：執行者自驗（kit 內部，規則與資料寫入）
手冊：不適用（kit，沒有畫面）
資源：手機 無；頻道 無；併主幹 收尾規則；閘門 無；等 無

## 不要做

- 不寫任何項目或客戶的名稱、資料或業務名詞（本 repo 公開）
- 不打 tag（由協調決定）
- 不在 kit 裡解讀明細內容

## 驗收

1. 交了 `detail` 的一輪，從 postgres 讀回的 `Answer.detail` 等於交出的值；沒交的讀回 None。會紅：讀取查詢沒選這一欄
2. 已有資料的舊表跑遷移後可寫可讀，舊列 `detail` 為 None。會紅：遷移漏掉
3. 使用者訊息是「文字＋一個 document」的陣列：紀錄的 `question` 只有文字、沒有 base64；agent 拿得到那個附檔（mimeType、filename、內容）。三個入口各一支測試。會紅：仍 `json.dumps` 整段
4. content 是純字串的舊請求行為不變。會紅：字串被當成陣列處理
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠；diff 審查（中級）；併 main 並 push，傳 [完成] 後停

## 進度

- 17:30 session-window：派出 backend-ak-record-detail
- 17:31 backend-ak-record-detail：開工，讀單與收尾規則，載 `python-expert`；Postgres 用臨時容器
- 17:39 backend-ak-record-detail：實作、測試、審查完成
  - 附檔介面：節點呼叫 `dev.chat.attachments.current_attachments()`，三個入口都經 `TurnInput.attachments`（MCP 是 `run_mcp_turn(attachments=)`，沒傳是空的）。用 contextvar 不放 graph state，base64 才不會進 checkpoint。續答與工具結果的輪次是空的
  - 驗收 1：`tests/test_record_detail_end_to_end.py`（Postgres，`RecordStore` 與管理端單筆都讀回，沒交是 None）、`test_detail_round_trip`（清單查詢也帶）
  - 驗收 2：`test_setup_adds_detail_to_existing_table`（舊列 None、補欄後可寫可讀、寫入後不能改；`setup=False` 還沒補時只少這一欄）
  - 驗收 3、4：`chat/tests/test_chat_attachments.py`（`/run`、`/invoke`、MCP、`run_turn`；紀錄與 checkpoint 沒有 base64；純字串不變）
  - 驗收 5：3.11 與 3.14 各 1300 passed、1 skipped；lint-imports、mypy、`pre-commit run --all-files` 綠
  - 暫定：只傳檔、沒打字算使用者送出的一輪，不走開場 flow、不呼叫分類器（理由：當成 agent 主動開場會重跑開場白，檔案沒人處理）
  - 暫定：content 陣列格式不對、是空的、或整則只有圖片聲音影片回 422；跟文字或 document 混在一起的圖片略過並記 warning（理由：靜默略過整則會變成空訊息）
  - 暫定：檔名讀 `metadata.filename`，沒有再讀那一項上的 `filename`（理由：協定的 document 沒有檔名欄位）
  - 暫定：管理端單筆多帶 `detail`，列表不帶（同依據與追問）
  - diff 審查：唯讀子代理載 `python-expert`，必修 0、可修 5，都已修：只傳檔時不拿空字串呼叫分類器；空陣列回 422；續答與工具結果的輪次在核心就不交附檔；補並行、同步節點、續答的測試；README 寫明 loguru 要設 `diagnose=False`，否則節點解碼失敗時 log 會帶附檔開頭。不修：舊表缺的是較早的欄位時，warning 會先報缺 `detail` 再重試（原本分批重試就如此，資料不會寫錯）
- 17:40 session-window：結案 backend-ak-record-detail @ b76af18
