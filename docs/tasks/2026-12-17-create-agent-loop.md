---
type: ticket
status: dispatched
session: backend-ak-create-agent
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T13:06:06
---
# 迴圈層改用 LangChain create_agent；流程圖分領域層與技術層

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/flow_builders.py`（`build_react_subgraph`、`_add_react_loop`）、`chat/dev/chat/open_exit.py`（`build_react_open_exit`）改建在 `langchain.agents.create_agent` 上；kit 自己的迴圈行為改寫成 middleware；`manifest`、`graphdoc`、`trace`、AG-UI 步驟事件認得 LangChain middleware 節點；標籤檔加工具的領域名稱與 middleware 的結果文字；README 與測試
契約：公開函式只增不改（兩個 build 函式簽名照舊，多一個選填的 `middleware=`）；manifest 加欄位時 schemaVersion 照 kit 規則升、讀取端收舊版
對應：賦能（引用端少寫迴圈；紀錄頁、文件區的流程圖用領域語言）
風險：中（開放出口與 ReAct 子圖換底層；步驟名稱改變影響 manifest、紀錄頁、文件區）
舊版 app 相容：不適用，函式庫

authorized: 「或是我們乾脆一個現成的harness 框架？不用自己開發那麼多」「要.開放出口是什麼意思」「紀錄下.星期四處理.你說的改變不大.只是多用langchain 一些功能」「盤點目前預計明天處理的工作. 現在可以開始處理」（2026-12-16，使用者對協調 mini-16 (3)）
authorized: 「我希望這邊可以同時給開發者和非技術人看. 這邊要是領域透明的」「可以」（2026-12-16，使用者對協調 mini-16 (3)；「可以」回答「照這個方向定嗎：預設顯示領域層，技術層用切換打開？」）
解讀（可駁回）：本單只換底層並把顯示需要的宣告備齊；單輪上限與上下文 middleware 只開放掛載、不設預設值（預設值用開放出口實測後另定）；紀錄頁的「領域／技術」切換是 faninsights 前端另一張單。

## 一句話

kit 的 ReAct 迴圈（約 150 行）就是 `create_agent` 的形狀：模型節點、`ToolNode`、判斷要不要呼叫工具的邊。改用它，呼叫上限、上下文裁剪、摘要、長期記憶都能直接掛 LangChain 內建 middleware，kit 只留治理層。換了之後步驟名稱會變，流程圖要分兩層：預設的領域層（做了什麼、對誰）給非技術人，技術層（節點 id、middleware 原名、耗時、token）給開發者。

## 資訊與規則

1. 現有行為全部保留，改寫成 middleware 或 create_agent 的參數：
   - 系統提示詞每輪補在最前面，前端宣告的「使用者在看什麼」接在後面
   - 前端工具每輪重新綁；同一則有前端與伺服器工具時先跑伺服器的；前端工具的呼叫讓這一輪結束交給 AG-UI
   - 模型喊了沒綁的工具，從回覆拿掉（含 content block 裡的）
   - 開放出口：只綁建構時驗過唯讀的工具、不綁前端工具、不串流 token、回答先跑 `after` 的後段節點再送
   - `Prompt` 的 trace metadata（prompt 名稱與 sha）
2. `middleware=`：兩個 build 函式都收，原樣掛上；kit 不預設任何上限或裁剪
3. 撞到上限類 middleware 時不丟錯：結束迴圈、帶已有的結果走後段（開放出口）或回答（子圖），結果記 `limit_reached`，事件與紀錄看得到是哪一個上限
4. 領域層的資料：
   - 標籤檔加 `[tools."<工具名>"]`：`label`（做了什麼，例「讀單子」）、選填的對象參數名（例 `path`），紀錄與事件據此組成「讀單子：<單號>」
   - kit 內建一份 LangChain 常用 middleware 的結果文字（例 呼叫上限：「查到上限，用手上的資料回答」；上下文裁剪：「前文太長，已精簡」），只在它真的起作用時產生
   - 沒起作用的 middleware 節點在領域層不出現
5. 技術層：節點 id 與 middleware 原名照實，耗時、token 照現在的 `timing`
6. graphdoc `--require-declared`：LangChain 的 middleware 節點算框架節點，不要求項目宣告；項目的工具沒有領域名稱時擋
7. manifest 讓讀取端（紀錄頁、文件區）分得出哪些節點屬領域層、哪些只在技術層；形狀由你定，寫進 manifest README 與 schema
8. README：kit 迴圈與 create_agent 的對照、怎麼掛上限與裁剪 middleware、領域層與技術層各看到什麼

## 最容易漏的地方

- 前端工具「這一輪結束」的行為：create_agent 預設會把所有工具呼叫送進 `ToolNode`，前端工具沒有實作會卡住或報錯（舊碼 `route_after_agent` 的理由）
- 開放出口變回串流：沒擋住的話，回答在後段檢查前就出現在畫面上，不會有錯誤訊息
- 舊紀錄的 manifestVersion 指的是舊節點名：紀錄頁用舊版 manifest 畫舊紀錄，新舊不能混
- ChatState 的其他欄位（intent、client_context、client_tools 等）在 create_agent 的 state schema 裡要保留，掉了不會報錯、只是靜默變空

實際路徑：組裝根 → `build_react_subgraph`／`build_react_open_exit`（內部 create_agent 加 kit middleware 加呼叫端 middleware）→ 圖節點 → 步驟事件（領域、技術兩層資料）→ 紀錄與 manifest
寫入端：兩個 build 函式是唯一建迴圈的地方
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo
- 不設上限、裁剪的預設值
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 既有的 ReAct 子圖、開放出口、前端工具、確認閘門測試全綠，沒有改期望值；改了的逐條在進度說明為什麼。會紅：行為漂移
2. 開放出口掛一個呼叫上限 middleware（上限 2），模型連續要工具：第 3 次前停下、走後段、結果 `limit_reached`，領域層出現「查到上限…」那一句。會紅：丟錯、或沒走後段
3. 開放出口不串流：串流事件裡沒有後段檢查前的 token。會紅：回答提早出現
4. 項目工具沒宣告領域名稱時 graphdoc `--require-declared` 紅；middleware 節點不要求宣告。會紅：反過來
5. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 13:06 session-window：派出 backend-ak-create-agent
