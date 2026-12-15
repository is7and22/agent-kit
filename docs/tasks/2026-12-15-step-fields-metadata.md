---
type: ticket
status: closed
session: backend-ak-step-metadata
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-15T19:35:11
closed_at: 2026-12-15T19:43:29
closed_sha: edd0e1a
---
# 步驟事件的額外欄位改放 metadata

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`chat/dev/chat/core.py`（`STEP_STARTED`、`STEP_FINISHED`、`RUN_STARTED` 的額外欄位）、`chat/dev/chat/mcp_entry.py`（讀步驟欄位的地方）、`manifest/README.md` 與 `chat/README.md` 的事件說明、測試
契約：公開函式簽名不改；事件的標準欄位（`stepName`、`threadId`、`runId`、`result`）不動
對應：賦能（共用層；前端接上才看得到每步耗時）
風險：中（事件形狀改變，所有串流入口的消費端受影響；只搬位置不改值）
舊版 app 相容：不適用，函式庫

authorized: 「如果可以取得全部步驟.前端的選擇就很大了」「要，改寫規則 10」「不用．依據你的規劃逐步派工」（2026-12-15，使用者對協調 mini-16 (3)）
解讀（可駁回）：v0.12.0 交付的步驟欄位到不了前端，修好屬同一批規劃的收尾。

## 一句話

項目前端實測：`@ag-ui/client` 1.0.5 在 `runAgent` 與 `connect` 都會剝掉事件本身認不得的欄位（原始碼 `[ag-ui][enforce]`「Removed unrecognised material」，沒有選項關），CopilotKit Runtime 轉送那一跳也用同一個 client。所以 v0.12.0 放在事件本身的 `stepIndex`、`status`、`durationMs`、token、`errorCode`、`RUN_STARTED.version` 全部到不了瀏覽器。留得下來的是各事件的 `metadata`（AG-UI 的開放物件，`ag-ui` 鍵保留給協定）、`ACTIVITY_SNAPSHOT.content`、`RUN_FINISHED.result`。

## 資訊與規則

1. `STEP_STARTED.metadata`：第幾步、開始時間
2. `STEP_FINISHED.metadata`：狀態、耗時、模型呼叫次數、輸入與輸出 token、錯誤代碼
3. `RUN_STARTED.metadata`：`version`
4. 欄位名與值照 v0.12.0（camelCase），只搬位置；事件本身不再放這些欄位（會被剝掉，留著是兩處同值）
3bis. `RUN_ERROR` 的 `stepCount`、`version`、`traceId` 同樣搬進 `metadata`（協調 [決定] 追加，同一類缺陷）
5. `metadata` 不用 `ag-ui` 這個鍵
6. `RUN_FINISHED.result`、`ACTIVITY_SNAPSHOT` 不動
7. README 改掉「額外欄位直接放在事件本身…原樣送出」那段，寫明 client 會剝、改放 metadata 的理由

## 最容易漏的地方

- `mcp_entry` 讀步驟事件組進度訊息；只改送出端不改它，MCP 進度會少了耗時，不會有錯誤訊息
- Python 端的測試直接讀事件物件屬性會照綠；至少一支測試照 JS client 的規則驗：序列化後只看標準欄位與 `metadata` 也拿得到全部值
- 不給 manifest 時事件逐字不變的那條既有保證照守

實際路徑：核心跑圖 → 每個節點送 `STEP_STARTED`、`STEP_FINISHED`（值在 `metadata`）→ AG-UI 串流 → CopilotKit Runtime 轉送 → 瀏覽器 `@ag-ui/client` → 前端讀 `metadata`
寫入端：不寫資料
驗收分派：執行者自驗
手冊：不適用（函式庫）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 不要做

- 不打 tag（協調打）
- 不改項目 repo

## 驗收

1. 序列化後的 `STEP_FINISHED` 只有標準欄位與 `metadata`，`metadata` 帶齊規則 2 的值。會紅：值還在事件本身或缺項
2. `RUN_STARTED.metadata.version` 等於 manifest 的 `version`。會紅：取不到
3. MCP 進度訊息照舊帶狀態（原本就不帶耗時，協調更正）。會紅：只改送出端
3bis. 序列化後的 `RUN_ERROR` 照 JS client 規則剝完，`metadata` 仍帶 stepCount、version、traceId。會紅：值還在事件本身
4. 不給 manifest 時事件與以前逐字相同；3.11、3.14 全部測試、mypy、lint-imports、pre-commit 綠；併 main 並 push，傳 [完成] 後停

## 進度
- 19:35 session-window：派出 backend-ak-step-metadata
- 19:36 backend-ak-step-metadata：開工；暫定：技術 skill `python-expert` 在這台載不到（已知），照現有程式與測試的寫法做
- 19:40 backend-ak-step-metadata：完成。`STEP_STARTED`、`STEP_FINISHED`、`RUN_STARTED` 的額外欄位搬進 `metadata`（值不改），事件本身不再帶；`collect_turn` 改讀 `RUN_STARTED.metadata.version`，MCP 進度改讀 `metadata.status`；`manifest/README.md`、`chat/README.md`、`core` 與 `agui` 的 docstring 跟著改
  - 測試：新增 `_as_js_client`，照事件型別宣告的欄位剝掉其餘欄位（模擬 JS client），步驟測試全部只讀剝完後的事件；另驗送出原文的 STEP 事件只有 `type`、`stepName`、`metadata`，`RUN_STARTED` 只有標準欄位加 `metadata`，也不用 `ag-ui` 鍵。會紅：把 core 還原，4 支紅；只還原 mcp_entry，MCP 進度那支紅（最後一則變成 `finished`）
  - 3.11、3.14 各 752 passed；lint-imports、mypy、pre-commit 綠
  - 暫定：驗收 3 寫「MCP 進度照舊帶耗時」，但 MCP 進度訊息原本只有 `<stepName> <status>`，從沒帶過耗時。照原格式保住 status，沒加耗時（加了會改掉訊息格式）
  - diff 審查：開唯讀子代理，`python-expert` 本機載不到（已知），照一般 Python 實務審。必修 0。可修全修：`agui` docstring 改成 `RUN_STARTED.metadata.version`，README 註明 `RUN_ERROR` 的額外欄位還到不了前端。不修也行改了 2 條：測試註解寫明 `_as_js_client` 是近似，拆開 core 的長行
  - 待協調：`RUN_ERROR` 的 `stepCount`、`version`、`traceId` 一樣會被 JS client 剝掉。不在本單範圍所以沒搬，要搬的話另開單
- 19:41 backend-ak-step-metadata：照協調 [決定] 做規則 3bis：`RUN_ERROR` 的額外欄位一併搬進 `metadata`
- 19:43 backend-ak-step-metadata：3bis 完成。`RUN_ERROR` 的 `stepCount`、`version`、`traceId` 改放 `metadata`，`collect_turn` 改從 metadata 讀；兩份 README 與 docstring 跟著改，manifest README 裡「RUN_ERROR 還到不了」那句刪掉
  - 會紅：只還原 core，錯誤流程那支紅（送出原文只能有 `type`、`message`、`metadata`；剝完後 metadata 要帶齊三個值）。同步入口另驗從 metadata 讀回 `stepCount`、`version`、`traceId`
  - 3.11、3.14 各 752 passed；lint-imports、mypy、pre-commit 綠
  - diff 審查：開唯讀子代理，照一般 Python 實務審（`python-expert` 本機載不到）。必修 0，可修 0。不修也行 2 條沒改：同步測試的 stepCount 只驗大於 0（同步回應拿不到步驟清單，精確值已由串流那支驗）；`version` 可不可選在兩份文件寫得不一樣，這是原本就有的，不在本單範圍
- 19:43 session-window：結案 backend-ak-step-metadata @ edd0e1a
