---
type: ticket
status: dispatched
session: backend-ak-gateway-misconfig
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T06:54:22
---
# 推論錯誤分類照閘道回應碼表：設定錯另成一類，不當成超載

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`contracts`（`dev.contracts.inference` 加一個錯誤類）、`infra`（`dev.infra.llm_errors` 的分類、`llm_policy`、README「超載、優先序與時限」一節）與其測試。其他子套件不動
契約：不適用（kit 內部介面；新類別是 `InferenceError` 的子類，既有 `except` 照舊抓得到）
對應：賦能（使用者看不到：部署設定改錯時，錯誤會被標成要維運處理，不會只顯示「系統忙碌」）
讀取：消費端（各項目的 domain）照新類別決定顯示；不改也照舊能跑
風險：中（改錯誤分類；分錯會讓可重試的情況被當成設定錯，或反過來）
authorized: 「要」（2026-12-18，使用者對協調 mini-16 (3)；回「要不要讓 agent-kit 把『設定錯』的 503 另外歸一類？」）

## 一句話

現在 429、503 一律歸 `InferenceOverloaded`（晚點再來）。infra-kit v0.6.1 的 endpoint-picker README「回應碼」一節查清楚 503 有四種：picker 全部摘除（JSON、帶 `Retry-After`）、閘道 `no backends available`（純文字，設定錯、重試不會好）、閘道 `connection refused`（純文字，實例掛了、可重試）、vLLM 自己的 503（JSON、不帶 `Retry-After`）。照那張表分類，把「設定錯、重試不會好」的另成一類。

## 這一步要改

1. 讀 infra-kit v0.6.1 `endpoint-picker/README.md`「回應碼」一節（唯一來源），逐列對到 kit 的錯誤類，進度列出對照表（回應碼、分辨條件、kit 的類）。表上分辨規則以它為準，不另訂
2. 新類別（名稱自訂，例 `InferenceMisconfigured`）：閘道回的設定類錯誤，至少含 `no backends available`；表上其他閘道純文字錯（`route not found`、`external processing failed` 等）逐一判斷屬「設定錯」還是「暫時」，理由寫進進度
3. `InferenceMisconfigured` 不重試，`retry_overloaded=True` 也不重試；帶 `status_code` 與閘道給的原文
4. 觀測：錯誤類別名稱進節點觀測（`NodeObserver` 已記的錯誤類欄位），讓儀表板分得出「設定錯」與「超載」
5. README 的錯誤類表加一列，寫明該怎麼辦（立即失敗、通知維運），並指向 infra-kit 回應碼表

## 最容易漏的地方

- 只看狀態碼：`no backends available` 與 `connection refused` 都是 503、都是純文字，只差 body。測試要兩種都送，斷言分到不同類
- 串流請求：錯誤在串流開始前回時走同一條分類；漏了串流路徑，串流的設定錯仍會被當成超載，不會有錯誤訊息
- 既有 `except openai.APIStatusError` 之類的消費端程式：新類別也要同時是原本的 openai 例外（照既有三類的做法）

## 不要做

- 不改其他三類的既有行為；不改 picker 或閘道
- 單子、README、測試不得出現任何客戶、主機、業務名詞（公開 repo）

實際路徑：節點呼叫模型 → `PolicyChatOpenAI` → 閘道回 503 純文字 → `to_inference_error()` 依 body 分類 → 丟 `InferenceMisconfigured` → 節點觀測記類別
寫入端：無新增持久寫入（觀測欄位沿用既有）
驗收分派：執行者自驗
手冊：不適用（理由：kit 開發者文件，README 即是）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 假伺服器（真 TCP）依回應碼表各送一次：四種 503、兩種 429、表上其他閘道錯誤；每種斷言 kit 丟的類別與表一致，進度貼對照結果
2. `no backends available`：請求只送 1 次（`retry_overloaded=True` 也是 1 次）；改成歸超載時這條會紅
3. 串流與非串流、同步與非同步四條路徑都驗驗收 1 的四種 503
4. 新類別同時是 openai 原例外，舊的 `except` 抓得到
5. 3.11 與 3.14 全套綠、pre-commit 綠
6. diff 審查：中風險，開審查子代理，進度寫「diff 審查：」一段

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定，執行 session 不打。
技術 skill：照 agent-kit CLAUDE.md 指定的技術 skill

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 06:54 session-window：派出 backend-ak-gateway-misconfig
