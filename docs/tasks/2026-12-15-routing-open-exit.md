---
type: ticket
status: closed
session: backend-ak-open-exit
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T23:28:08
closed_at: 2026-12-15T23:44:56
closed_sha: "1650061"
---
# Routing 的開放出口做成共用元件

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/`（新增開放出口的建構函式，建在 `flow_builders.build_react_subgraph` 之上；`IntentRouter` 的 `default_flow` 可直接接它）、`manifest/`（節點宣告加「這是開放出口」的可選欄位與 schema）、README 與測試
契約：公開函式只增不改；manifest schema 加一個可選欄位，舊 manifest 照樣通過驗證
對應：賦能（共用層；項目接上才看得到）
風險：中（新元件；唯讀限制靠宣告，寫錯會讓模型拿到會寫入的工具）
舊版 app 相容：不適用，函式庫

authorized: 「分流後面加一個開放的出口  這感覺可以當作一個通用的初始設計. 也保留給agent 彈性」「要」（2026-12-15，使用者對協調 mini-16 (3)；「要」回答「要照這樣把『分流後的開放出口』寫進 agent 設計方法，並開 agent-kit 單做成共用元件嗎？」）
解讀（可駁回）：元件是可選的，agent 不用就等於不開出口。

## 一句話

用 Routing 的 agent，已知用途走固定流程，分流認不出的問題（一句問兩件事、不在已知用途內）走一個開放出口，由模型從唯讀工具裡自己挑。這張把出口做成共用元件，各 agent 不自寫。

## 資訊與規則

1. 建構函式收：模型、工具清單、系統提示詞、出口之後要接的節點（agent 自己的後段檢查，例如遮蔽、引用檢查）。命名照 Agent 類 pattern 的慣例（`build_react_*`）
2. 工具一律要宣告唯讀（例：MCP 工具的 `readOnlyHint`，或本 kit 自己的唯讀標記）；有任何一個沒宣告或宣告不是唯讀，建構時就丟錯，錯誤訊息寫出是哪個工具、該怎麼改
3. 出口回答後必經呼叫端給的後段節點，不直接到結束；沒給後段節點時要明說（參數必填，給空要顯式寫）
3bis. 出口不把模型 token 直接串流給使用者：送出的是後段節點處理後的最終文字，進度靠步驟事件（協調 [決定]，出口要過後段檢查的條件）
3ter. manifest 加欄位照 README 規則升 schemaVersion 到 2，讀取端同時收 1 和 2（協調 [決定]）
4. 出口是一個圖節點，所以它出現在 `timing.nodes`；manifest 的節點宣告加可選欄位標出「這是開放出口」，紀錄與前端靠它認出「這一輪走了出口」
5. 步驟事件、紀錄合併寫入、manifest 產出照現有核心走，不另開路
6. README 寫：何時用、三個條件（唯讀、過後段檢查、紀錄看得出）、回答一定要有依據的 agent 可以不用

## 最容易漏的地方

- 唯讀只看工具名稱或描述：名稱叫 `get_*` 的工具照樣可能寫入；要看宣告，且沒宣告就擋（fail closed）
- 出口的模型回覆沒宣告成回覆節點：`IntentRouter` 的白名單會丟掉它的 token，症狀是出口完全不回話（`build_react_subgraph` 已處理，包一層時別弄掉）
- 出口的後段節點接錯：測試只看回答有出來會照綠；要有一支測試驗後段節點確實跑過（例如後段節點改寫回答，最後看到的是改寫後的）

實際路徑：使用者提問 → 分流認不出 → 開放出口（模型挑唯讀工具、回答）→ 呼叫端的後段檢查 → 結束；步驟事件與紀錄照核心送出，manifest 標出出口節點
寫入端：不寫資料（紀錄由核心既有路徑寫）
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo
- 不寫客戶資料、主機位址、密鑰、業務名詞（本 repo 公開）

## 驗收

1. 給一個沒宣告唯讀的工具，建構時丟錯且訊息指名那個工具。會紅：建得起來
2. 用假模型跑一輪走出口：模型叫了唯讀工具、回答經過後段節點（後段改寫可見）、`timing.nodes` 有出口節點、manifest 該節點標為出口。會紅：任一項缺
3. 接在 `IntentRouter` 的 `default_flow` 上，分類不到的問題走出口，使用者收到的是經後段處理後的回覆（後段改寫可見），模型原始 token 沒有直接串出去（協調 [決定] 改寫）。會紅：收到未經後段的原文，或沒回話
4. 舊 manifest（沒有新欄位）照樣通過 schema；3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 23:28 session-window：派出 backend-ak-open-exit
- 23:29 backend-ak-open-exit：[問題] schemaVersion 要不要升、串流與後段檢查衝突，傳協調；協調 [決定] 升 2、出口不串流（單子已改 3bis、3ter、驗收 3）
- 23:44 backend-ak-open-exit：[完成] 實作與驗收
  - 新增 `dev.chat.open_exit.build_react_open_exit`（建在 `build_react_subgraph` 共用的 `_add_react_loop` 上）。節點 `exit_agent ⇄ exit_tools → after… → exit_reply`；`exit_agent` 不貼 `@llm_reply_node`，最終文字由 `exit_reply`（`@text_reply_node`）在後段之後送出
  - 唯讀：只認 `metadata["effect"] == "read"`（`@domain_tool`）與 `metadata["readOnlyHint"] is True`（MCP）；沒宣告、宣告不是唯讀、兩者矛盾都丟 `NotReadOnlyToolError`，列出工具名與改法。用戶端工具不綁，模型喊出的未綁定呼叫從回覆拿掉
  - manifest：`metadata.open_exit`（只收 true），`schemaVersion` 升 2、驗證收 1 與 2；1 版寫 `open_exit` 在 JSON Schema（if/then）與 Python 兩層都擋。`build_manifest` 從節點函式上的宣告讀，不從標籤檔讀
  - 暫定：出口節點名用 `exit_*`，`IntentRouter` 建構時擋出口節點與別的 flow 的回覆節點同名（回覆白名單只認節點名、跨 flow 取聯集，審查找到的洩漏）
  - 暫定：後段節點用新 id 另加回答時 `exit_reply` 丟 `RuntimeError`（原文會留在對話歷史）；後段節點宣告成回覆節點時建構就擋
  - 暫定：`IntentRouter` 樣板回覆節點送出時改用 `extract_text`（模型 content block 接到樣板節點時不送 block 原形）；固定字串行為不變
  - 已知限制：同一個 flow 裡同時掛一般 ReAct 子圖與出口、且 after 節點取名 `agent` 時撞名檢查看不到（只比對不同 flow）；出口再包深一層子圖時 manifest 標不到（manifest 本來只展開一層）
  - 既有測試改一處：`manifest/tests/test_manifest.py` 的 `schemaVersion == 1` 改成 2（協調決定升版）
  - 驗收 1–3：`chat/tests/test_chat_open_exit.py`（假模型會真的串流，router 裡另有一條一般 ReAct flow）；驗收 4：`manifest/tests/test_manifest.py` 新增段。拿掉唯讀檢查、出口改串流、後段沒接上、拿掉宣告、拿掉撞名檢查、拿掉 extract_text 各跑過一次，都有測試紅
  - 驗證：3.11、3.14 全部測試綠（含 Postgres 測試，829 passed），mypy、lint-imports（13 kept）、pre-commit 綠；審查後的最後一輪修正只動 chat，chat 與 manifest 測試兩版再跑一次綠
  - diff 審查：唯讀子代理兩輪。`python-expert` skill 在本機找不到（Skill 工具回 Unknown skill，~/.claude/skills 也沒有），改用一般 Python／LangGraph 標準。第一輪 2 重要 4 小：跨 flow 撞名讓原文被串出、樣板節點送 content block 原形、串流測試用不串流的假模型驗不到、未綁定呼叫留在 state、JSON Schema 沒擋 1 版帶新欄位、後段另加回答原文留歷史，全部修正並加會紅的測試。第二輪確認 6 項到位，剩 3 小：tool_use block 沒清（已修並加測試）、註解寫錯模組（已修）、同 flow 內撞名（列已知限制）
- 23:44 session-window：結案 backend-ak-open-exit @ 1650061
