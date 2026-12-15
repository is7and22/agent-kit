---
type: ticket
status: closed
session: backend-ak-mcp-meta
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T18:49:45
closed_at: 2026-12-15T18:53:13
closed_sha: ca4e78e
---
# MCP 進度通知讀不到 MCP SDK v2 的 meta

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/mcp_entry.py` 的 `progress_from_context` 與它的測試、README
契約：`progress_from_context`、`run_mcp_turn` 的簽名不改
對應：賦能（共用層；MCP 呼叫端看得到進度，使用者介面不變）
風險：低（只改讀取 meta 的方式，讀不到時行為同現在：不送通知）
舊版 app 相容：不適用，函式庫

authorized: 「不用．依據你的規劃逐步派工」（2026-12-15，使用者對協調 mini-16 (3)）
解讀（可駁回）：v0.12.0 交付的 MCP 進度通知在實際 SDK 下不會送，修好屬同一批規劃的收尾。

## 一句話

v0.12.0 的 `progress_from_context` 用 `getattr(meta, "progressToken")` 取 token；項目接上時發現 MCP Python SDK v2 給的 meta 是 dict、鍵是 `progress_token`，結果一則進度通知都不送，測試因為用物件替身而是綠的。

## 資訊與規則

1. meta 是物件（`progressToken` 屬性）或 dict（`progress_token` 或 `progressToken` 鍵）都讀得到 token
2. 讀不到 token 時照舊回 `(None, None)`，不丟例外
3. 測試的替身照 SDK 實際形狀做：至少一支用真的 `mcp` 套件建出的 Context／RequestContext（`mcp` 在 dev 依賴裡就用；不在就照 SDK v2 原始碼的形狀寫 dict 替身，並在測試註明出處版本）

## 最容易漏的地方

- 只補 dict 而拿掉物件那條，舊版 SDK 的呼叫端會靜默失去進度，不會有錯誤訊息
- 替身形狀照記憶寫會重蹈覆轍：先印出實際 SDK 的 meta 再寫

實際路徑：MCP 客戶端呼叫工具並帶 progressToken → SDK 建 Context → `progress_from_context` 取 token 與送通知函式 → `run_mcp_turn` 每個節點送一則進度
寫入端：不寫資料
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改 faninsights

## 驗收

1. meta 為 dict（`progress_token`）時取得到 token，`run_mcp_turn` 送出進度通知。會紅：照 v0.12.0 的寫法
2. meta 為物件（`progressToken`）時照舊送；沒帶 token 不送。會紅：拿掉物件那條或沒 token 也送
3. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 18:49 session-window：派出 backend-ak-mcp-meta
- 18:52 backend-ak-mcp-meta：先印實際 SDK（mcp 2.3.0）：`_extract_meta` 給 dict `{'progress_token': ...}`；另 SDK v2 的 Context 在請求外取 `request_context`／`session` 丟 `ValueError`，`getattr` 預設值擋不住，一併收成 `(None, None)`
- 18:52 backend-ak-mcp-meta：`progress_from_context` 讀 dict（`progress_token`，也收 `progressToken`）與物件（`progressToken`）兩種 meta；簽名不改。測試加一支用真 `mcp` 的 `ServerRequestContext`＋`Context` 接 `run_mcp_turn`（session 用替身記呼叫）
- 18:52 backend-ak-mcp-meta：暫定：token 不是 str／int 或是 bool 時當沒帶（照 MCP 規格與 SDK 自己的 `progress_token_from_params`；可回頭）
- 18:52 backend-ak-mcp-meta：會紅已驗：換回 v0.12.0 寫法，新測試 4 支紅；拿掉物件那條，既有物件測試紅。沒 token 不送由既有 `test_mcp_without_token_sends_nothing` 與新的無 token 案例守
- 18:52 backend-ak-mcp-meta：3.14、3.11 各 739 passed／52 skipped，mypy、lint-imports（13 kept）、pre-commit 綠
- 18:52 backend-ak-mcp-meta：diff 審查：風險低，不開子代理。另記：開工指令要載的 `python-expert` skill 在本機找不到（Skill 工具回 Unknown skill，~/.claude/skills 與 dave 都沒有），照 repo 既有寫法進行
- 18:53 session-window：結案 backend-ak-mcp-meta @ ca4e78e
