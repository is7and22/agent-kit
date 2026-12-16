---
type: ticket
status: closed
session: backend-ak-create-agent
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T13:06:06
closed_at: 2026-12-16T13:38:11
closed_sha: e5fb769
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
- 13:09 backend-ak-create-agent：問協調：撞到上限時回答從哪來（LangChain 塞的是英文假回覆）。裁定：允許多一次不綁工具的收尾呼叫，英文訊息不送、不進回答；上限只計帶工具的呼叫，收尾另計；子圖收尾照串流，開放出口收尾先跑 after；失敗不重試。驗收 2 改讀為「第 3 次帶工具的呼叫前停下，接一次不綁工具的收尾呼叫」
- 13:36 backend-ak-create-agent：實作完成。迴圈改用 `create_agent`，kit 的迴圈行為做成 `kit_loop` middleware（`chat/dev/chat/react_loop.py`）；兩個 build 函式加選填 `middleware=`；manifest 升 3 版（`layer`、`tools`、`effects`），讀取端照收 1、2 版；標籤檔加 `[tools]`；graphdoc `--require-declared` 擋沒寫領域名稱的工具，middleware 節點與 `model` 節點算框架；trace 標技術層節點、工具帶領域名稱；STEP_FINISHED 與紀錄的 timing 帶 `toolCalls`、`effect`；outcome 加 `limit_reached`；四份 README 更新
- 13:36 backend-ak-create-agent：改了期望值的既有測試，逐條：
  - test_chat_open_exit.py：節點名 `open/exit_agent` → `open/model`（兩處），create_agent 的模型節點名固定是 `model`；schemaVersion 2 → 3；同名隔離那條原本拿 `exit_agent` 撞別的 flow 的串流節點，現在出口模型節點帶 nostream 標籤，同名不再是問題，改成拿 `after` 的節點撞靜態回覆節點，另加兩條（after 節點不得跟迴圈節點同名、出口模型節點與串流 flow 同名可以）
  - test_chat_llm_token_whitelist.py、test_chat_marker_collection_nested.py、test_chat_prompt_trace.py：ReAct 子圖的模型節點 `agent` → `model`，同上理由
  - manifest/tests/test_manifest.py：schemaVersion 2 → 3（兩處）；「還沒有的版本」從 3 改 4
- 13:36 backend-ak-create-agent：暫定：
  - `build_manifest` 遇到圖上的工具沒寫 `[tools]` 不擋，領域層改寫工具名；擋在 graphdoc `--require-declared`（正式環境啟動不因此掛掉）
  - `open_exit.AGENT_NODE`、`TOOLS_NODE` 名稱保留、值改成 `model`、`tools`
  - 上限 middleware 的 `thread_limit` 與 `SummarizationMiddleware` 掛在這兩個 build 函式裡會靜默失效（計數跨輪不留；摘要的刪除傳不到外層圖，外層歷史只多一則英文摘要），建構時丟 `ValueError`。上下文裁剪的結果文字照單子收進 manifest，直接用 create_agent 的圖讀得到。要在 flow 裡支援裁剪需另開單
  - 只有 `ModelCallLimitMiddleware`、`ToolCallLimitMiddleware`（含子類）會觸發收尾：建構時複製一份、替它們塞的假回覆打標記，收尾只認標記
- 13:36 backend-ak-create-agent：技術 skill `python-expert` 載不到（Skill 工具回 Unknown skill，這台機器與 dave repo 都沒有），寫程式與審查照一般 Python 標準
- 13:36 backend-ak-create-agent：diff 審查：唯讀子代理（python-expert 載不到，同上）。重要 3 條已修：(1) 收尾原本認「沒有模型標記的 AIMessage」，會把呼叫端 guardrail 的拒絕或遮蔽換掉、多打一次 LLM，改成只認上限 middleware 的標記，加測試；(2) SummarizationMiddleware 在子圖裡弄亂外層歷史、(3) thread_limit 不生效，兩者改為建構時擋，README 寫明。既有 1 條已補測試：混合呼叫先跑伺服器工具原本沒有測試守。小事已修：收尾回答連 content block 與 additional_kwargs 的工具呼叫一起清。留著的：收尾呼叫不經呼叫端的 wrap_model_call（照裁定不套 fallback／retry，動態提示詞與 PII 輸入遮蔽也不套）；呼叫端 after_model 在 AIMessage 後補 ToolMessage 時，「只剩用戶端工具就結束」不觸發；wrap_model_call 型 middleware 自己呼叫 LLM 的 token 在子圖裡可能被串出（待確認，未實測）。另：graphdoc `--require-declared` 會開始擋沒寫 `[tools]` 的既有項目，用 kit 迴圈的項目節點名會從 `agent`／`exit_agent` 變成 `model`，升版時要跟著改標籤檔
- 13:36 backend-ak-create-agent：驗收：1 既有測試綠（改的期望值見上）；2 `test_limit_in_open_exit_stops_before_the_third_tool_call_and_answers_with_what_it_has`；3 `test_limit_in_open_exit_does_not_stream_before_after_nodes`；4 `test_require_declared_wants_tool_domain_names_but_not_middleware_nodes`；拿掉收尾、nostream、框架節點判斷、收尾標記、伺服器先跑，各自讓對應測試轉紅。5 Python 3.11 與 3.14 各 856 passed、57 skipped；mypy、lint-imports、pre-commit 綠
- 13:38 session-window：結案 backend-ak-create-agent @ e5fb769
