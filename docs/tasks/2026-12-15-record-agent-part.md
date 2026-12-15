---
type: ticket
status: closed
session: backend-ak-record-part
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T18:14:46
closed_at: 2026-12-15T18:42:54
closed_sha: 9e4fbfc
---
# 紀錄由核心與 agent 各給一部分，核心合併後寫一次

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat`（`dev.chat.core` 的紀錄：agent 透過介面交出自己那一部分，核心合併後寫一筆）；`record`（若 `NewAnswer` 要補欄位）；README 與測試
契約：只新增公開介面與帶預設值的參數；`build_copilot_router`、`RecordingConfig`、`ChatAgent`、`record_turns` 的既有呼叫不改也照常運作（不交 agent 部分時行為與 v0.12.0 相同）；要改既有簽名就停下來回報
對應：賦能（共用層，使用者看不到；faninsights 改接另開單）
風險：高（紀錄寫入路徑改動，影響所有入口；存進去的問題可能含個資）
舊版 app 相容：不適用，函式庫

authorized: 「要」（回「要把人的決定寫進紀錄併進正在跑的紀錄合併寫入單嗎？」）「應該是各自寫一部分.靠介面溝通.核心寫核心該寫的.agent 寫一部分.兩邊合起來才是全部數據」「不是各自寫.是要數據合併一次寫」（2026-12-15，使用者對協調 mini-16 (3)）
解讀（可駁回）：資料分兩邊來，寫入只有一次，由核心寫；agent 不直接寫資料庫。

## 一句話

v0.12.0 的核心寫紀錄時，問題取請求原文、toolCalls 只收工具事件的名稱與狀態、角色取已驗身分、每輪都寫。faninsights 接上時發現會掉 agent 才知道的資料，所以暫時關掉核心的紀錄、由 agent 自己寫。這張讓 agent 交出它那一部分，核心合併後寫一筆。

## 資訊與規則

1. 核心那一部分：入口、身分（租戶、使用者）、耗時與各節點摘要、token、outcome、trace id、manifest 版本、回答文字
2. agent 那一部分，介面交出（每項都可不交，不交時用核心的值）：
   - 要存的問題（例：遮蔽個資之後的版本）
   - 工具呼叫明細（例：引用了哪幾筆資料，`cite` 的 `cited`；工具屬哪個服務）
   - 角色（跑完某個節點才知道的，例：小助手 N0 判定的角色）
   - 這一輪記不記（例：被入口擋下的一輪不留紀錄）
3. 合併後寫一次。同一個欄位兩邊都給時，以 agent 給的為準
4. 一輪中途失敗或取消：照 v0.12.0 已有的行為寫一筆失敗紀錄，agent 那部分拿得到多少就帶多少；不得留下兩筆
5. agent 說「不記」的那一輪一筆都不寫，也不記 error（現在只能靠 `role_of` 回 None 擋，每次拒絕記一行 error）
6. 人的決定進紀錄：一輪是續答（resume）時，紀錄帶人的決定：誰回覆（已驗身分）、何時、回應哪個中斷 id、哪個動作（例：確認、取消）、修改後的內容與理由（有才帶）。中斷那一輪與續答那一輪查得出是同一件事。欄位形狀由你定，認不得的決定照 `read_decision` 當取消記
7. 介面形狀由你定（例如 graph 結束時的 state 欄位、一個 CUSTOM 事件，或給 `RecordingConfig` 一個回呼），寫進 README 並說明選擇理由。三個入口（串流、同步、MCP）都照同一條路收

## 最容易漏的地方

- agent 交出的部分在最後一步才定（例：遮蔽在 N1，但角色在 N0、引用在 N8），收集點要在整輪跑完之後，不能在第一個事件就取
- 交了「不記」但核心仍寫了失敗紀錄（例：入口擋下時直接拋例外），不會有錯誤訊息，要有測試
- 問題原文不得因為 agent 交了遮蔽版就仍寫進別的欄位或 log
- 不交 agent 部分的既有項目行為要逐字不變

實際路徑：使用者從某入口提問 → 核心跑圖、收集步驟與耗時 → agent 在跑的過程中透過介面交出它那一部分 → 整輪結束，核心合併兩部分（或依 agent 的「不記」略過）→ 寫一筆回答 → 管理端單筆讀得到遮蔽後的問題、引用與角色
寫入端：回答只由核心寫；agent 那一部分不寫資料庫，只經介面交給核心；測試從呼叫端走到資料表（含 Postgres）
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改 faninsights

## 驗收

1. agent 交遮蔽後的問題：資料表裡的 question 是遮蔽版，原文不出現在紀錄任何欄位。會紅：存了原文
2. agent 交引用明細：管理端單筆的 toolCalls 帶 `cited`。會紅：只剩名稱與狀態
3. agent 交角色（圖跑到中途才定）：紀錄的角色是 agent 給的，不是已驗身分的。會紅：取到身分的角色或 None
4. agent 交「不記」：資料表零筆、log 沒有 error。會紅：寫了一筆或記了 error
5. 續答：中斷一輪、續答確認一輪，續答那筆帶決定（誰、何時、中斷 id、確認），且查得出對應的中斷那筆；送認不得的決定記成取消。會紅：決定沒進紀錄、兩筆對不起來
6. 三個入口各一筆、中途取消一筆失敗紀錄且帶到 agent 已交的部分；不交 agent 部分的既有測試全綠
7. 3.11、3.14 全部測試（含 Postgres）、mypy、lint-imports、pre-commit 綠；diff 審查寫進進度；併 main 並 push，傳 [完成] 後停

## 進度
- 18:14 session-window：派出 backend-ak-record-part
- 18:16 backend-ak-record-part：開工。python-expert skill 在本機找不到（Skill 工具回 Unknown skill，檔案系統也沒有），照 repo 既有風格寫；審查子代理同樣載不到
- 18:32 backend-ak-record-part：併入單子規則 6（人的決定進紀錄），接著做
- 18:42 backend-ak-record-part：完成。介面 `dev.chat.record_part.submit_record_part(question=, tool_calls=, role=, record=)`：節點在跑的過程中交，contextvars 暫存（同 `emit_flywheel_signal`），核心在 `run_turn` 開暫存、整輪跑完寫入時合併，同欄位以 agent 為準；`record=False` 三條路（結束、例外、取消）都零筆、不記 error；角色檢查從開頭移到寫入時。規則 6：中斷那筆記 `interrupt_ids`，續答那筆記 `decision`（userId、role、decidedAt、interruptId、action、edited?、reason?），`answers` 加兩欄 jsonb（setup 補、缺欄位退回），管理端單筆多 `interruptIds`、`decision`。驗收 1–7 自驗：3.11、3.14 各 785 passed（含 Postgres，本機暫起 postgres:16）、mypy、lint-imports 13 條、pre-commit 綠
  - 暫定：選 contextvars 不選 state 欄位、CUSTOM 事件或回呼（理由寫在 chat/README「agent 交的那一部分」）；`tool_calls` 交了整份取代核心收的，不逐筆合併（規則 3「以 agent 給的為準」最直接的讀法）
  - 暫定：決定的修改內容與理由讀 payload 的 `edited`、`reason` 鍵（kit 原本沒有這兩個鍵的慣例）；`record_turns` 舊接法不記決定與中斷 id（拿不到客戶端回應的 interruptId）
  - 暫定：核心入口缺角色的那行 error 前綴從 `[core]` 改 `[record]`，記在根 README 相容性變更
  - 觀察（非本單造成，未處理）：一輪失敗時 `IntentRouter` 的 `logger.exception` 在 loguru 預設 stderr handler（diagnose=True）下會印出區域變數，包含問題原文；用 `dev.infra.log.bridge_loguru` 拿掉預設 handler 的服務不會。單子「不得寫進 log」若要涵蓋這裡要另開單
  - 觀察：用 `task.cancel()` 取消跑著 IntentRouter 的核心 task 時，CancelledError 沒有往外傳，task 等節點跑完才正常結束；`aclose()`（客戶端斷線那條路）正常。沒在 main 上另外驗證，取消測試照既有做法用 `aclose()`
  - diff 審查：開唯讀子代理兩次（36cb89e 一次、規則 6 的 1b24f80..e8803c5 一次），CLAUDE.md 指定的 `python-expert` 在本機找不到、兩次都沒載到，改以一般 Python、async、Postgres 正確性審。兩次都必修 0。已修：巢狀暫存記 warning、暫存加執行緒鎖、`tool_calls` 深拷貝、取消路徑補 `record=False` 測試、根 README 相容性說明補齊、讀中斷 id 移到寫入判斷之後、沒值的新欄不放進 INSERT（只缺兩欄的舊表不撞缺欄位）、`read_decision` 措辭、`reason` 非字串轉 JSON、record/README 補欄位。不修：中斷那一輪讀兩次 checkpoint（要動 `_with_interrupt_ids` 的結構，留著並在 docstring 寫明）；`interrupt_id` 只取一個（422 與比對已保證最多一筆）；`\u0000` 寫不進 jsonb（既有 question 欄同樣問題，另開單才合理）
- 18:42 session-window：結案 backend-ak-record-part @ 9e4fbfc
