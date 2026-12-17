---
type: ticket
status: closed
session: backend-ak-gateway-misconfig
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T06:54:22
closed_at: 2026-12-18T07:03:53
closed_sha: "335e205"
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
- 07:03 backend-ak-gateway-misconfig：實作完成，新類 `InferenceMisconfigured`（`dev.contracts.inference`）；分類在 `dev.infra.llm_errors.to_inference_error()`，不重試在 `llm_policy` 的回應鉤子

  **對照表**（來源：infra-kit v0.6.1 endpoint-picker README「回應碼」，分法同其 `judge.go` 的 `classify`：非 JSON、去頭尾空白後比對狀態碼與字樣）

  | 回應碼 | 分辨條件 | kit 的類 | 驗收 1 結果 |
  |---|---|---|---|
  | 429 picker | JSON `error.type: overloaded`、帶 `Retry-After` | `InferenceOverloaded`（`retry_after` 有值） | 綠 |
  | 429 vLLM | JSON、無 `Retry-After` | `InferenceOverloaded` | 綠 |
  | 503 picker | JSON `error.type: unavailable`、帶 `Retry-After` | `InferenceOverloaded` | 綠 |
  | 503 閘道 | 純文字 `no backends available` | `InferenceMisconfigured` | 綠 |
  | 503 閘道 | 純文字 `connection refused` | `InferenceOverloaded`（照舊） | 綠 |
  | 503 vLLM | JSON、無 `Retry-After` | `InferenceOverloaded` | 綠 |
  | 500 閘道 | 純文字 `external processing failed` | `InferenceModelError`（照舊） | 綠 |
  | 504 閘道 | 純文字 `request timeout` | `InferenceModelError`（照舊） | 綠 |
  | 404 閘道 | 純文字 `route not found` | `InferenceMisconfigured` | 綠 |
  | 400 vLLM | JSON | `InferenceModelError`（照舊） | 綠 |

  **其他閘道純文字錯誤的判斷**
  - `route not found`（404）→ 設定錯：表上寫「立即失敗，改 base URL 或路徑」、不可重試，是部署設定錯。暫定：歸 `InferenceMisconfigured`（理由：符合「設定錯、重試不會好」；原本歸 `InferenceModelError`，SDK 本就不重試 404，影響只在 `except InferenceModelError` 不再接到它；要退回只需從 `GATEWAY_MISCONFIG` 拿掉一列）
  - `connection refused`（503）→ 暫時：實例掛了、picker 摘除後會好，表上「可，隔 1 秒」。留在 `InferenceOverloaded`，不改既有行為
  - `external processing failed`（500）→ 暫時：picker 重啟中，表上「可重試」。留在 `InferenceModelError`
  - `request timeout`（504）→ 不是設定錯：上游慢，表上「當失敗，縮短請求或請維運調時限」。留在 `InferenceModelError`。注意：SDK 預設會照 `max_retries` 重試 504，表上寫不直接重試；單子規定不改其他類行為，這次不動，要改另開單
  - vLLM 的 404（模型名錯）、401 雖也是設定錯，但不是閘道純文字錯，照單子範圍不動

  **驗收**
  1. 假伺服器（真 TCP）逐列送，類別與上表一致：`tests/test_gateway_misconfig_end_to_end.py::test_each_row_of_the_table` 10 列綠
  2. `no backends available` 只送 1 次：`test_no_backends_is_sent_once`，`retry_overloaded` False／True × 四條路徑共 8 條綠。會紅已驗：拿掉回應鉤子，True 的 4 條紅（送 3 次）；分類改回只看狀態碼，16 條紅。對照組 `connection refused` 在 `retry_overloaded=True` 照舊交回 SDK 重試（`max_retries=1` 送 2 次）
  3. 四種 503 × ainvoke／invoke／astream／stream：`test_four_503s_on_every_path` 16 條綠（串流在開始前收到錯誤，走同一條分類）
  4. 同時是 openai 原例外：`no backends available` 是 `openai.InternalServerError`、`route not found` 是 `openai.NotFoundError`，`__cause__` 是原例外
  5. 觀測：`NodeObserver` 的 `error.type` 記 `InferenceMisconfigured`／`InferenceOverloaded`，`test_node_observer_records_the_class` 綠（讀取端驗證：寫入後由節點觀測讀回類名）
  6. 3.11 與 3.14 全套 1004 passed、58 skipped；mypy、lint-imports、pre-commit 綠

  **diff 審查**：唯讀子代理審 `origin/main..HEAD`。項目指定的 `python-expert` skill 在這台機器上沒有安裝（找遍 `~/.claude` 與 dave，前一張單也同樣找不到），照一般 Python 正確性審查。結論無必修。審查者看過 openai SDK 原始碼：非 JSON body 以去空白字串存在 `exc.body`；串流錯誤在丟例外前已讀 body；鉤子裡讀 body 後 SDK 用快取，連線照常歸還。審查者也用突變測試確認會紅。已修：infra README 模組表「三類」改「四類」；`InferenceOverloaded`、`InferenceModelError` docstring 註明閘道設定錯除外；`classify_failure` 對純的 `InferenceMisconfigured` 與 `_dual` 造的結果一致（5xx 回 `UNAVAILABLE`）。不修：測試用 `httpx` 造例外（既有測試同樣做法）；fixture 加 `wait_closed`（3.12 起會等 keep-alive 連線，可能卡住）；404 只測非串流（SDK 本就不重試 404）
- 07:03 session-window：結案 backend-ak-gateway-misconfig @ 335e205
