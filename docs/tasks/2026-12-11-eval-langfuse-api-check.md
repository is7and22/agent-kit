---
type: ticket
status: dispatched
session: backend-ak-langfuse-api
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-11T16:32:19
---
# eval 的 Langfuse 兩個模組在 Cloud 上還能不能用：查清楚、寫測試釘住現況

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`eval/` 子套件的 `dev.eval.langfuse_experiment`、`dev.eval.langfuse_sync` 與它們的測試、`eval/README.md`；其他子套件不動
契約：不用改，本單只查與補測試；要改公開介面先停下回報
對應：賦能（使用者看不到：開發用的評估工具）
風險：低（只動 dev 群組的評估工具，不碰任何 agent 執行路徑）
舊版 app 相容：不適用，函式庫

## 一句話

一個引用 agent-kit 的項目回報：Langfuse Cloud 在 2026-11-16 移除了 v3 的 dataset run API（`/api/public/datasets/{name}/runs` 回 410），experiment 改由 OTel 屬性合成（Langfuse 文件「Experiments via OpenTelemetry」）；舊的 `dataset-run-items` 寫得進去，但新的 experiment 畫面讀不到。agent-kit 的兩個 Langfuse 模組可能受影響。這張單查清楚各自壞了沒、壞在哪，用測試把現況釘住，回報修法選項。

authorized: 「agent-kit 查 Langfuse API 這個也派」（2026-12-11 16:33，使用者對 mini-16，回進度表「agent-kit 查 Langfuse API：Langfuse Cloud 拿掉了一個 API，有兩個同步功能可能失效」）

## 資訊與規則

- 查的對象：兩個模組各自呼叫的 Langfuse API 與 SDK 方法，逐一對照 Langfuse 現行文件與 changelog（附連結與日期），標出「仍可用／已移除／可用但新畫面讀不到」
- 回報的項目另指出一點：`langfuse_experiment` 用 SDK 的 `run_experiment`，experiment item 連到的是 SDK 自己建的 trace，不是被評的 agent 那一筆 trace。一併查證並寫進結論
- 有 Langfuse 測試專案的 key 就實打一次（只送本 repo 測試用的假題目）；沒有就寫「未實打」與理由，不向任何人要 key
- 修法只寫選項與代價（例：改走 OTel 屬性 `langfuse.experiment.*`、改用 SDK 新版的哪個方法），不實作，回報後由協調定

實際路徑：`eval/dev/eval/` 下兩個模組被項目呼叫的入口
寫入端：無（只查與加測試）
驗收分派：執行者自驗
手冊：不適用（函式庫，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 自己的分支併 main；閘門 無；等 無

## 驗收

1. 結論表：兩個模組各自用到的每個 API 或 SDK 方法一列，狀態附來源連結與日期。會紅：有一個呼叫點沒列，或狀態沒有來源
2. 測試釘住現況：對已移除的端點，用替身回 410 時模組的行為（報錯、靜默略過或寫成功）有一支測試斷言。會紅：模組行為改了而測試沒跟著改
3. 修法選項至少兩個，各寫要改的檔與對引用項目的影響。會紅：只有一個選項或沒寫影響
4. Python 3.11 與 3.14 的測試綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 「寫得進去」不等於「看得到」：舊 API 回 2xx 而新畫面讀不到時，模組會回報成功，不會有錯誤訊息。結論要分開寫這兩件
- 只查官方 SDK 的 docstring 會漏掉 Cloud 端已經移除、而 SDK 舊版還留著的方法；以 Cloud 的 changelog 與實際回應為準

## 不要做

- 不改兩個模組的實作與公開介面，不打 tag
- 不搬項目的程式進來（項目建議把 `EvalStamp`、`LangfuseApi` 移進 agent-kit，不在本單範圍）
- 發現非改不可才能查下去，停下來回報

## 進度
- 16:32 session-window：派出 backend-ak-langfuse-api
