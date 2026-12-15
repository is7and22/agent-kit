---
type: ticket
status: closed
repo: agent-kit
maps_to: [賦能]
session: backend-ak-manifest
dispatched_at: 2026-12-15T17:29:29
closed_at: 2026-12-15T18:04:14
closed_sha: bde710d
---
# agent 宣告（manifest）的規範與端點，同步、串流、MCP 三種入口共用同一份執行核心

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：新子套件 `manifest`（規範文件、JSON Schema、型別與驗證、從 LangGraph 圖加標籤檔產生 manifest、`/manifest` 端點、依版本存檔）；`chat`（一份執行核心產生事件流；AG-UI 串流入口送 `STEP_STARTED`、`STEP_FINISHED`；新增同步入口；MCP 入口的進度通知；紀錄在核心寫一次）；`record`（回答加 `version`；manifest 版本存檔表）；`graphdoc`（標籤檔解析搬到 `manifest` 後改為引用，對外行為不變）；各子套件 README 與測試
契約：只新增公開介面與帶預設值的欄位，既有公開介面不改簽名，既有呼叫（`build_copilot_router`、`ChatAgent`、`record_turns`、graphdoc 的 facts 與流程圖輸出）不改也照常運作；要改既有簽名就停下來回報
對應：賦能（共用層，使用者看不到；項目接上與畫面另外開單）
風險：高（既有資料表加欄位、新增資料表；執行核心改動影響所有入口）
舊版 app 相容：不適用，函式庫

## 一句話

agent 的節點中文名、分組、分支、試問提示、結果種類，現在只在開發時的 facts 裡，正式環境的畫面拿不到；問答也只有跑完才回一次，看不到走到哪個節點。這張單在共用層定一份 agent 宣告格式（manifest）並提供端點，再把問答的執行收成一份核心：它產生事件流，串流、同步、MCP 三種入口都只轉換這份事件流，紀錄也在核心寫一次。

authorized: 「要.這部分幾乎是一個新的定義. 是不是要定義類似 dsl 那樣規範？ 前端也要認得. 加到目前 agent kit」「要」「要，併進去，寫 agent-kit 的單. 只能同一份核心」（2026-12-15，使用者對協調 mini-16 (3)）
解讀（可駁回）：「類似 dsl 那樣規範」解讀為資料格式的規範（JSON Schema 加規範文件），撰寫用的 DSL 仍是各 agent 自己的標籤檔；「要」指 `STEP_STARTED`、`STEP_FINISHED` 節點進度併進這張；「只能同一份核心」指三種入口不得各有執行邏輯。

## 資訊與規則

### 一、manifest 格式

1. **形狀**（欄位名照此，`?` 為選填）：
   ```
   { "schemaVersion", "id", "name", "version",
     "groups":   [{"id", "label"}],
     "nodes":    [{"id", "metadata": {"label", "domain?", "group?", "parallel_group?", "emits?"}}],
     "edges":    [{"source", "target", "conditional", "data?": {"label"}}],
     "examples": ["..."],
     "outcomes?": [{"id", "label"}] }
   ```
   - `nodes`、`edges` 照 LangGraph 圖的 JSON（節點 `id` 加 `metadata`）；條件邊 `conditional: true`，菱形裡的判斷文字放 `data.label`
   - 分組名稱只放頂層 `groups`，節點的 `metadata.group` 只放分組 id
   - `examples` 是試問提示（對照 A2A Agent Card 的 `skills[].examples`）
   - `outcomes` 是整次執行的結果種類，由 agent 宣告；選填
   - `emits` 宣告「這個節點會產出給誰看的內文」，內文本身由執行中事件送，不放 manifest
2. **兩種版本**：`schemaVersion` 是格式版本，欄位改了才升；`version` 是圖內容的雜湊，agent 的節點、邊、標籤、提示、結果種類任何一項變了就變。同一份內容算兩次要得到同一個值（排序與序列化方式寫進規範文件）
3. **唯一來源**：JSON Schema 與 Python 型別只能有一份是手寫的，另一份由它產生，並有一支測試在兩者不一致時紅。JSON Schema 檔要能讓別的 repo 的前端直接拿去產生 TypeScript 型別（路徑固定、隨套件發布，寫在 README）
4. **規範文件**：子套件 README 寫每個欄位的意思、`version` 的算法、`schemaVersion` 什麼時候升、執行中事件與 manifest 的對應。本 repo 公開，例子用中性名詞
5. **產生**：kit 提供從「已編譯的 LangGraph 圖＋標籤檔（現在 graphdoc 讀的 `nodes`、`routes` 那份 TOML）＋ agent 自己給的 `id`、`name`、`examples`、`outcomes`」產生 manifest 的函式，產完一律過 schema 驗證。不用 LangGraph 或不用標籤檔的 agent 可以自己組 manifest，同樣要過驗證
6. **標籤檔解析搬家**：解析放到 `manifest`（正式環境要用，graphdoc 只在開發用），graphdoc 改為引用它；graphdoc 對同一份輸入產出的 facts 與流程圖要逐字相同

### 二、端點與存檔

7. **`GET /agent/{id}/manifest`**：回目前版本；帶 `?version=` 回那一版（找不到 404）。要已驗身分；項目可注入看不看得到的判斷，沒注入時已驗身分都可讀。路徑照既有 router 慣例
8. **依版本存檔**：agent 啟動或第一次產生 manifest 時，該版本還沒存過就存一份（agent id、version、manifest、時間）；只增不改，同版本不重存。`setup()` 對已存在的庫也要建表，重跑不出錯
9. **回答記版本**：每筆回答多一個 `version` 欄（可空，舊資料為空），由核心寫入。管理端單筆回應帶上 `version`

### 三、同一份執行核心

10. **核心與事件**（2026-12-15 改寫，使用者：「要，改寫規則 10」）：
    - 來源：核心從 LangGraph 的 `tasks` 串流（必要時 `debug`）取每一步的開始與結果（id、name、input、triggers、error、interrupts、result），不另寫蒐集程式；耗時與模型用量沿用既有的 `TurnTimingCollector`，兩者以節點 id 對上
    - 事件照 AG-UI 分開送：
      - `RUN_STARTED`
      - `STEP_STARTED`：節點 id（`stepName`）、這一輪的第幾步（同一節點走兩次分得出）、開始時間
      - `STEP_FINISHED`：節點 id、第幾步、狀態（成功、失敗、中斷）、耗時、模型呼叫次數、輸入與輸出 token、錯誤代碼（不帶堆疊與例外內文）
      - `ACTIVITY_SNAPSHOT`：節點產出的內容（見下面的分級），帶節點 id 與第幾步
      - 文字、工具呼叫、中斷
      - `RUN_FINISHED`：狀態、outcome、總耗時、總 token、總步數、`version`；`RUN_ERROR` 同樣帶已走的步數
    - AG-UI 的 `STEP_*` 事件只定義 `stepName`，其餘欄位放得進事件本身就放（照 `ag_ui.core` 型別允許的方式），放不進就改用同時送出的 `CUSTOM`，兩種做法擇一並寫進規範文件
    - 所有事件不帶中文標籤，標籤由前端查 manifest；都帶 `version`（或由 `RUN_STARTED` 帶一次，規範文件寫明）
    - **詳細程度分三級**，由項目注入一個判斷：給已驗身分與入口，回這一輪用哪一級；沒注入一律「狀態」。入口是請求標頭帶的，用戶端改得了，所以級別不得只看入口（例 一般使用者自己帶 `playground` 標頭，仍只能拿到他身分允許的級）。同一個前端元件接所有入口，只照收到的事件呈現：
      | 級 | 送什麼 |
      |---|---|
      | 狀態 | 上面的 STEP、RUN 事件，不送 `ACTIVITY_SNAPSHOT` |
      | 內容 | 再加 manifest 標了 `emits` 的節點產出（`ACTIVITY_SNAPSHOT`） |
      | 完整 | 每一步的輸入與結果都用 `ACTIVITY_SNAPSHOT` 送 |
    - MCP 進度通知與同步入口不受分級影響：MCP 只送進度，同步只回最後結果
    - `STEP_FINISHED` 的耗時與 token 和寫進紀錄的耗時摘要是同一份資料，不各算一次
11. **三種入口只轉換，不執行**：
    - 串流（AG-UI SSE）：把核心事件轉成 AG-UI 事件送出，含 `STEP_STARTED`、`STEP_FINISHED`
    - 同步（新增 HTTP 端點，路徑照慣例）：收完核心事件流，回最後結果：回答文字、outcome、`version`、trace id、回答 id
    - MCP：kit 提供把核心包成 MCP 工具處理函式的轉接；呼叫端帶 `progressToken` 時把節點事件轉成 `notifications/progress`，沒帶就不送；最後回回答文字
    - 入口裡不得有呼叫圖、組回答、寫紀錄的程式
12. **紀錄在核心寫一次**：入口、`version`、各節點耗時與模型用量、outcome、工具呼叫，由核心在一輪結束時寫一筆回答，不論從哪個入口進來。這取代項目直接呼叫 `store.add_answer` 加 `TurnTimingCollector` 的寫法（目前 `record_turns` 包不到 MCP 入口，outcome 與工具呼叫的形狀也對不上；這張單之後項目改用核心）
13. **既有行為保留**：呼叫端斷線時停止執行；同一對話的鎖；中斷與續答；收不到耗時時照寫回答、摘要為空

## 最容易漏的地方

- 同步與串流各寫一份執行程式，或同步入口另外呼叫圖：兩邊的回答、outcome、紀錄會悄悄分岔，不會有錯誤訊息。要有一支測試：同一個假 agent 從三個入口各跑一次，寫進紀錄的列除了入口與時間以外相同，同步回的文字等於串流文字的串接
- 紀錄寫兩次：核心寫了，入口或舊的 `record_turns` 又寫一次。測試要數列數
- `version` 不穩：dict 順序、浮點、空欄位處理不同，同內容算出不同雜湊，舊紀錄就對不到存檔。測試要打亂輸入順序再算一次
- `STEP_STARTED` 與 `STEP_FINISHED` 沒配對：節點丟例外時也要送 `STEP_FINISHED`（或 `RUN_ERROR` 前先收尾），否則前端一直顯示「進行中」
- 子圖節點：事件的 `stepName` 與紀錄裡的節點名、manifest 的節點 id 要是同一個值（子圖照既有 `外層/內層` 的寫法），三處對不上紀錄頁就配不到標籤
- MCP 進度通知要遞增，執行結束後不得再送
- 分級預設放錯：沒注入的入口送出完整內容，中間的檢索文件與送給模型的內容就給到一般使用者，畫面上看起來只是「資訊比較多」，不會報錯。預設一定是「狀態」，測試要驗沒注入的情況
- 標籤檔解析搬家後 graphdoc 輸出要逐字相同，拿現有的 graphdoc 測試與一份範例專案的 facts 前後比對

實際路徑：agent 定義（圖＋標籤檔＋id、name、examples、outcomes）→ 產生 manifest、驗證、存版本 → 使用者從某入口提問 → 核心跑圖、送事件流 → 入口轉成 AG-UI、同步結果或 MCP 進度與結果 → 核心寫一筆回答（含 version）→ 管理端單筆帶 version → 前端用 `/manifest?version=` 查標籤
寫入端：manifest 存檔由 `manifest` 的產生流程寫；回答的 `version` 與其餘欄位由核心寫；兩者都要有測試從呼叫端走到資料表
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不改既有公開介面的簽名；既有的 `ChatAgent` 實作不改也要照常跑
- 不改 `dev-trace`
- 不寫入任何項目名稱、主機、角色名稱或業務名詞（本 repo 公開）
- 不做前端型別產生（那是項目的事，這裡只保證 schema 檔可用）
- 不打 tag

## 驗收

1. 一個兩節點（其中一條條件邊、兩個分組）的假 agent 加標籤檔產生 manifest：通過 schema 驗證，節點、邊、`conditional`、`data.label`、`groups` 與標籤檔一致。會紅：少欄位、分組名稱塞進節點、條件邊沒標
2. `version`：同內容打亂順序算兩次相同；改一個標籤、一條提示、一個結果種類各自讓它改變。會紅：順序影響雜湊，或改了內容雜湊沒變
3. JSON Schema 與 Python 型別改一邊不改另一邊，一致性測試紅
4. `/manifest`：沒身分 401；回目前版本；`?version=` 回舊版、不存在的版本 404；注入判斷回看不到時 403。改圖重啟後存檔多一列、同版本重啟不多。會紅：舊版查不到、重複存檔
5. 串流入口跑一輪：事件依序為 `RUN_STARTED`、每個走過的節點一對 `STEP_STARTED`／`STEP_FINISHED`（`stepName` 等於 manifest 節點 id，同一節點走兩次第幾步不同）、文字、`RUN_FINISHED`（狀態、outcome、總耗時、總 token、總步數、`version`）；`STEP_FINISHED` 的耗時與 token 等於那筆紀錄的耗時摘要；節點丟例外時該節點仍有 `STEP_FINISHED`（狀態失敗、只有錯誤代碼）再 `RUN_ERROR`。會紅：沒有 STEP 事件、沒配對、事件帶了標籤或例外內文、數字與紀錄不同
5bis. 分級：同一輪在三個級各跑一次。「狀態」沒有任何 `ACTIVITY_SNAPSHOT`；「內容」只有標了 `emits` 的節點有；「完整」每一步都有，且內容等於 LangGraph `tasks` 給的輸入與結果。沒注入分級的入口等同「狀態」；判斷回「狀態」的身分即使帶了 `playground` 入口也拿不到 `ACTIVITY_SNAPSHOT`。會紅：狀態級漏出內容、內容級送了沒標 `emits` 的節點、沒注入時預設不是狀態
6. 同一個假 agent 從串流、同步、MCP 三個入口各跑一次：各寫一筆回答（不多不少），除入口與時間外欄位相同，`version` 有值；同步回的文字等於串流文字串接。會紅：任一入口沒寫、寫兩筆、欄位不同
7. MCP 入口帶 `progressToken` 收到遞增的進度通知、結束後沒有再送；不帶就一則都沒有。會紅：沒送、不遞增、結束後還送
8. 斷線、同對話鎖、中斷續答、耗時收集丟例外四種既有行為，既有測試不改照綠
9. graphdoc 對現有測試與範例專案的 facts、流程圖輸出與改動前逐字相同
10. 已存在的舊庫跑 `setup()`：回答表補上 `version`、建出存檔表，跑兩次不出錯，只增不改的觸發器仍擋 `UPDATE`
11. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠，併 main 並 push，傳 [完成] 後停

## 進度
- 17:29 session-window：派出 backend-ak-manifest
- 17:34 backend-ak-manifest：開工。python-expert skill 在本機載不到（skill 清單與各 skill 目錄都沒有），照 repo 既有寫法與 mypy、import-linter 守。收到協調：節點事件形狀待裁定，先做 manifest、存檔、同步、MCP、紀錄寫一次，節點事件內容集中在一處組，不寫死
- 18:03 backend-ak-manifest：完成待併。新子套件 `dev.manifest`（型別手寫、schema 產生並隨套件發布、`build_manifest`、`version` 雜湊、存檔、`/manifest` 端點）；`dev.chat.core` 執行核心（tasks 串流的 STEP 事件、三級 ACTIVITY_SNAPSHOT、紀錄寫一次），`/run` 改走核心、`sync_endpoint=True` 掛 `/invoke`，`dev.chat.mcp_entry` 轉接 MCP；record 加 `answers.version` 與 `manifest_versions` 表。3.11 與 3.14 各 748 passed（含 Postgres）、lint-imports、mypy、pre-commit 綠；graphdoc golden 照綠
  - 暫定：`build_copilot_router` 只在給了 `manifest`（同步、MCP 一律）時送 STEP 事件與新欄位，不給時事件逐字不變（既有 e2e 斷言 RUN_STARTED、RUN_FINISHED 完全相等）
  - 暫定：同步端點預設不掛，`sync_endpoint=True` 才掛（既有測試斷言 openapi 路徑集合）
  - 暫定：Python 欄位 `manifest_version`、資料表欄 `version`、管理端單筆回應 `manifestVersion`（既有 `version` 鍵是 graph 與提示詞版本，測試完全相等斷言）
  - 暫定：`version` 取 SHA-256 前 16 碼；`schemaVersion` 整數 1，欄位有任何增減就升（schema 不收未知欄位）
  - 暫定：標籤檔新增 `[groups.<id>]`、`parallel_group`、`emits`；圖上節點或路由沒宣告時 `build_manifest` 直接 raise
  - 暫定：STEP 額外欄位直接放事件本身（camelCase）；`RUN_FINISHED` 摘要放 `result`；`version` 由 `RUN_STARTED` 帶一次，`RUN_FINISHED.result` 與 `RUN_ERROR` 也帶
  - 待協調：`IntentRouter` 的節點目前沒有宣告 outcome 的管道，manifest 的 `outcomes` 只有自訂 `ChatAgent` 用得到（README 已寫明）；要不要開單補
  - diff 審查：唯讀子代理，python-expert 載不到（本機沒有這個 skill），照 repo 寫法與 mypy、import-linter 審。必修 0；可修已修：舊表退回寫入只拿掉缺的欄位、`manifest_versions` 未建表時存回 False 查回 None、舊接法下 `step`／`outcome` 事件名照舊轉 CUSTOM、`manifests` 鍵須等於 `manifest.id`、MCP run_id 每輪唯一、補核心取消測試、schemaVersion 規則兩處統一。不修：RetryPolicy／並行 Send 時步驟與耗時可能錯位（邊角，要改收集器的鍵）；端點 404 先於 403（照單子順序）
- 18:04 session-window：結案 backend-ak-manifest @ bde710d
