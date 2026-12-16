---
type: ticket
status: closed
session: backend-ak-client-tool-resend
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-16T15:52:44
closed_at: 2026-12-16T16:04:04
closed_sha: 1e0d74a
---
# 舊的前端工具呼叫每一輪都再送一次

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/intent_router.py`（`_stream` 裡接 `client_tool_call` 的那段與 `_has_client_tool_call`）、`chat/dev/chat/agui.py`（第二道去重）、測試
契約：公開函式不改
對應：賦能（同一個前端動作不會被重做；使用者看得到的症狀是同一張確認卡或同一個前端動作重複出現）
風險：中（前端工具會做寫入動作，重送可能重做一次）
舊版 app 相容：不適用，函式庫

authorized: 「確定要處理不需要我確認就直接派工」（2026-12-16，使用者對協調 mini-16 (3)；看完待辦清單後的常設指示）
解讀（可駁回）：來源是 backend-ak-context-layers 的 diff 審查（13:58 進度）：「舊的前端工具呼叫每一輪都會再送一次 client_tool_call，_stream 的去重只在同一次 stream」。本單只修重送，不改確認閘的行為。

## 一句話

`on_chain_end` 的輸出帶著整段對話的 messages，裡面上一輪已經送過、也已經有結果的前端工具呼叫，在下一輪又被當成新的送出去。只該送這一輪新產生、還沒有結果的呼叫。

## 資訊與規則

1. 一個前端工具呼叫（以 tool_call id 認）在一段對話裡最多送一次
2. 判斷「這一輪新的」不靠位置猜：已有對應 ToolMessage 的不送；同一段對話已送過的 id 不送（存在 state，跨輪保留）
3. agui 的第二道去重保留，只記日誌

## 最容易漏的地方

- 只在同一次 stream 去重：單一輪測試會綠，要兩輪以上才看得到
- 前端工具帶結果回來的那一輪（resume 或新的 run 帶 tool result）：那一輪本來就不該再送原呼叫

實際路徑：前端 → AG-UI run → IntentRouter `_stream` → `on_chain_end` → `client_tool_call` 事件 → 前端
寫入端：送出紀錄（已送過的 id）只由 `_stream` 寫
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不改確認閘、不改事件格式
- 不打 tag

## 驗收

1. 第一輪模型呼叫前端工具 A（送一次）→ 前端帶結果回來 → 第二輪使用者再問一題、模型呼叫前端工具 B：第二輪只送 B。會紅：第二輪又送 A
2. 同一輪模型同時呼叫兩個前端工具：兩個都送、各一次。會紅：去重把第二個吃掉
3. 3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 15:52 session-window：派出 backend-ak-client-tool-resend
- 16:03 backend-ak-client-tool-resend：完成。`ChatState` 加 `sent_client_tool_call_ids`（只由 `_stream` 寫）：一輪開始時以它為已送集合，圖跑完時併進這一輪送出的；同一批 messages 已有 ToolMessage 的呼叫不送。暫停在 interrupt 時不寫 state（實驗證實 `aupdate_state` 會讓暫停中 task 的 interrupt 消失），改從暫停中的 checkpoint 以發送判準推回已送的呼叫，下一輪跑完時一併寫入。agui 第二道去重原本就只記日誌，未改
  - 驗收：`chat/tests/test_chat_client_tool_call_resend.py` 6 支（驗收 1、2，結果沒回、讀寫同則確認後、確認後下一輪、取消後下一輪），舊實作下 5 支紅（取消那支是後補）。3.11、3.14 各 890 passed；lint-imports、mypy、pre-commit 綠
  - 暫定：`react_loop.py` 的 `ChatAgentState` 補同名欄位（範圍外，既有測試要求它鏡像 `ChatState` 每個欄位）
  - 暫定：寫入送出紀錄失敗只記日誌，不讓已送完內容的一輪變成 error（理由：紀錄是輔助，有結果的呼叫仍由 ToolMessage 擋）
  - diff 審查：唯讀子代理；`python-expert` skill 在本機找不到，照一般 Python 正確性標準審。無必修。建議四項：寫入失敗包 try（已改）、沒有 id 的呼叫也進跨輪紀錄（已改，記去重鍵）、同 thread 並行會互蓋（註解記明，不支援並行）、flow 送出呼叫後又在 flow 內部 interrupt 時續跑會重送（repo 內無此拓撲，舊實作同樣重送，docstring 記明前提）
  - 已知限制：上一條最後一項；若要涵蓋需 flow 層配合，另開單
- 16:04 session-window：結案 backend-ak-client-tool-resend @ 1e0d74a
