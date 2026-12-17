---
type: ticket
status: closed
session: backend-ak-gateway-timeout
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-18T07:04:45
closed_at: 2026-12-18T07:09:56
closed_sha: 3ca52a6
---
# 閘道 504 request timeout 歸逾時類，不讓 SDK 自動重試

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra` 的 `dev.infra.llm_errors` 分類與 `llm_policy` 的重試標頭、README 錯誤類表一列，與其測試
契約：不適用（kit 內部；`InferenceTimeout` 已存在）
對應：賦能（使用者看不到：模型慢到閘道逾時，不會再被重送一次，把等待時間拉長一倍、GPU 再多跑一份）
讀取：消費端照 `InferenceTimeout` 處理，不必改
風險：低（只改一種回應的分類與重試）
authorized: 「逾時應該是getway 外面處理」（2026-12-17，使用者對協調 mini-16 (3)；設計確認第 1 題：逾時由呼叫端定，不立即重試）
authorized: 「要」（2026-12-18，使用者對協調 mini-16 (3)；回「agent-kit 把設定錯的 503 另歸一類」，該單執行端回報 504 照舊重試、與回應碼表不符）
協調解讀（可駁回）：設計已定「逾時不要立刻重試」，infra-kit 回應碼表 504 列也寫「不直接重試」，這張是把漏網的一種回應對齊，不是新決定。

## 一句話

閘道設了 `gateway.request_timeout` 時，上游在時限內沒回標頭會回 504、純文字 body `request timeout`（infra-kit v0.6.1 endpoint-picker README「回應碼」504 列）。kit 現在把它歸 `InferenceModelError`，SDK 照 `max_retries` 重試。改歸 `InferenceTimeout`，不重試。

## 這一步要改

1. 504 且 body 是 `request timeout`：歸 `InferenceTimeout`，回應加 `x-should-retry: false`
2. 其他 504（不是這個 body 的）照舊，進度寫明理由
3. README 錯誤類表 `InferenceTimeout` 那列的「什麼時候」補上這一種

## 最容易漏的地方

- 只改分類沒關重試：例外類別對了，但 SDK 在分類前已經重試過，請求送了兩次，不會有錯誤訊息。驗收 1 要數請求次數

## 不要做

- 不改其他類別

實際路徑：節點呼叫模型 → 閘道 504 `request timeout` → kit 不重試 → 丟 `InferenceTimeout`
寫入端：無
驗收分派：執行者自驗
手冊：不適用（理由：kit 開發者文件）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 假伺服器（真 TCP）回 504 `request timeout`：串流與非串流、同步與非同步各一次，伺服器只收到 1 次請求，丟 `InferenceTimeout`；`max_retries=2` 時也是 1 次。改回舊分類時會紅
2. 504 其他 body 照舊行為
3. 3.11 與 3.14 全套綠、pre-commit 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定，執行 session 不打。
技術 skill：照 agent-kit CLAUDE.md 指定的技術 skill

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 07:04 session-window：派出 backend-ak-gateway-timeout
- 07:07 backend-ak-gateway-timeout：做完。504 純文字 `request timeout`（去頭尾空白比對）在回應鉤子讀 body 後標 `x-should-retry: false`（不看 `retry_overloaded`），`to_inference_error` 歸 `InferenceTimeout`、`status_code=504`，仍是 `openai.InternalServerError`。README 錯誤類表 `InferenceTimeout` 列與「怎麼分」表 504 列已改
- 07:07 backend-ak-gateway-timeout：其他 504（別的純文字、JSON body）照舊歸 `InferenceModelError`、交回 SDK 重試。理由：只有閘道 README 寫明的這個字樣確定是 `gateway.request_timeout` 到了；其他 504 不知道是誰回的，維持原行為最保守。對照組測試 `test_other_504_is_still_retried` 驗兩種各送 2 次（`max_retries=1`）
- 07:07 backend-ak-gateway-timeout：驗收 1 `test_gateway_timeout_is_sent_once`（四條路徑 × `retry_overloaded` 兩值、`max_retries=2`，數假伺服器收到的請求）。會紅：換回舊的 `llm_errors` 與 `llm_policy` 9 條紅；只換回 `llm_policy`（分類對、沒關重試）8 條紅在 `requests == 1`
- 07:07 backend-ak-gateway-timeout：既有 `test_gateway_misconfig_end_to_end.py` 的 `GW_TIMEOUT` 列預期由 `InferenceModelError` 改為 `InferenceTimeout`：單子本身就是改這一列的分類，屬範圍「與其測試」
- 07:07 backend-ak-gateway-timeout：3.11、3.14 全套各 1016 passed、58 skipped；pre-commit 綠
- 07:07 backend-ak-gateway-timeout：暫定：`python-expert` skill 在這台與 repo 都找不到（Skill 工具回 Unknown skill），照現有程式的寫法寫。風險低，不開 diff 審查子代理
- 07:07 backend-ak-gateway-timeout：觀察（沒改）：`dev.contracts.inference` 的 `InferenceModelError` docstring 寫「503 以外的 5xx」，現在 504 `request timeout` 歸逾時，字面略不準；契約檔不改，交協調決定要不要另開單
- 07:09 backend-ak-gateway-timeout：協調裁定改契約說明文字：`InferenceModelError`、`InferenceTimeout`、`InferenceMisconfigured` 三個 docstring 對齊現在的分類（504 `request timeout` 歸逾時、`connection refused` 歸超載），行為不動；3.11、3.14 全套與 pre-commit 綠
- 07:09 session-window：結案 backend-ak-gateway-timeout @ 3ca52a6
