---
type: ticket
status: dispatched
session: backend-ak-record-effect
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T16:22:00
---
# 紀錄明細輸出帶出 effect 與 tool_calls

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/record_admin.py` 的 `_timing_wire`，與其測試
契約：不適用（kit 自己的輸出形狀；README 有寫明細欄位的話同步）
對應：賦能（使用者為什麼看不到：消費端的流程圖領域層要用這兩欄寫 middleware 與工具的結果句）
讀取：消費端紀錄明細頁讀 timing.nodes[]
風險：低（只加可省略的欄位）
舊版 app 相容：舊紀錄沒有這兩欄，輸出照舊不帶

authorized: 「我希望這邊可以同時給開發者和非技術人看. 這邊要是領域透明的」「可以」（2026-12-16，使用者對協調 mini-16 (3)；流程圖領域層寫 middleware 起作用時的結果）
authorized: 「確定要處理不需要我確認就直接派工」（2026-12-16，使用者對協調 mini-16 (3)）

## 一句話

`record/dev/record/model.py` 的 NodeTiming 已存 `effect` 與 `tool_calls`，但 `_timing_wire` 輸出時只帶 node、durationMs、modelCalls、inputTokens、outputTokens，消費端拿不到，領域層的結果句出不來。

## 資訊與規則

1. 有值才帶：`effect`（字串）、`toolCalls`（陣列，形狀照 `ToolCallTarget.to_dict` 轉 camelCase，與同檔第 324 行 `toolCalls` 的寫法一致）
2. 沒有值不帶這個鍵（不是 null）

## 最容易漏的地方

- 子圖內節點（`外層/內層`）的 effect 也要帶；只測外層節點會漏

實際路徑：紀錄明細 API → `_timing_wire` → timing.nodes[]
寫入端：既有（turn_timing 寫入 NodeTiming.effect、tool_calls）
驗收分派：執行者自驗
手冊：不適用（kit 無使用者手冊）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：節點有 effect 與 tool_calls 時輸出帶 `effect`、`toolCalls`；沒有時兩個鍵都不出現。會紅：沒帶或帶 null
2. 測試：子圖內節點的 effect 也帶出。會紅：只處理外層
3. 3.11 與 3.14 全套綠、lint-imports、mypy、pre-commit 綠，併 main 並 push，不打 tag，傳 [完成]

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 16:22 session-window：派出 backend-ak-record-effect
