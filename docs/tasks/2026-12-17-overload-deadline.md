---
type: ticket
status: closed
session: backend-ak-overload-deadline
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-17T20:42:58
closed_at: 2026-12-17T21:06:26
closed_sha: be4d50b
---
# 超載錯誤類、優先序 header、節點與整張圖的時限、派背景工作的 port

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`infra/`（LLM 工廠、`llm_errors`、新的 submit 轉接）、`contracts/`（submit port）、圖的執行入口（時限）、對應測試與 README
契約：跨 repo 的 header 約定見下「優先序 header」，infra-kit 同日的 picker-backpressure 單用同一份，不得各自改名
對應：賦能（使用者看不到：尖峰時重要請求不被拖累、卡住的步驟有上限）
讀取：消費端捕捉超載與逾時錯誤類；消費端用 submit port 派工作
風險：中（改 LLM 呼叫路徑與錯誤分類；分錯會讓該重試的不重試，或超載時重試把排隊拉更長）
舊版 app 相容：不適用（kit 內部；新增錯誤類與設定，不帶設定時行為不變）
authorized: 「現在如果要對比〔客戶項目〕這些功能都要上去.包含 aegra」（2026-12-17，使用者對協調 mini-16 (3)）
authorized: 「先寫代碼.明天透過跳板可以呼叫〔客戶〕正式環境的gpu」（2026-12-17，使用者對協調 mini-16 (3)）
協調解讀（可駁回）：本單只做 kit 側；閘道判斷在 infra-kit，項目怎麼用另開單。

## 一句話

閘道滿了會對「可丟」的請求回 429。kit 要讓消費端宣告每次呼叫的優先序、把 429 認成「超載」而不是一般錯誤、替每個節點與整張圖訂時限，並提供派背景工作的 port，讓項目不必 import 佇列套件。

## 優先序 header（跨 repo 約定）

- header 名 `x-inference-priority`，值 `critical`、`standard`、`sheddable`
- 消費端可以在圖、節點或單次呼叫宣告，越內層越優先；沒宣告就不帶 header（閘道當 `standard` 或依呼叫來源對應）

## 這一步要改

0. 先盤點（寫進進度「步 0」段）：`llm_errors` 現在怎麼分類 429、503 與逾時；LLM 工廠的 timeout 與 SDK 重試設定；kit 有沒有圖或節點層級的時限；送出 header 的位置
1. 錯誤類：429 與 503 歸成「超載」類，帶 `Retry-After`（有的話）；kit 預設不自動重試這類（SDK 的自動重試對這兩個狀態碼要關掉或由設定控制）
2. 優先序：依上面的約定加 header
3. 時限：節點時限與整張圖的時限都可設定。模型呼叫的實際 timeout 取「節點時限」與「整張圖剩餘時間」的較小者；超過時中止進行中的呼叫（關閉連線，閘道靠這個通知 GPU 停）並丟「逾時」類錯誤，與超載、模型錯誤分開
4. submit port：`contracts/` 定介面（工作名稱、參數、可選的佇列類別），`infra/` 給兩個轉接：Celery（可選依賴）與行程內同步執行（開發與測試用）；納入 autoconfig
5. README：錯誤類一覽、header 約定、時限怎麼設、submit 怎麼注入

## 最容易漏的地方

- SDK 內建重試常常預設會重試 429，kit 不關的話「預設不重試」是假的，而且沒有錯誤訊息，只是排隊變長。測試要用假伺服器數實際收到幾次請求
- 逾時要真的中止連線，只丟例外而讓背景的 HTTP 請求繼續跑，GPU 不會停
- 整張圖剩餘時間要往下傳；只看節點時限會讓最後一個節點超過整張圖的上限

## 不要做

- 不做閘道端判斷；不碰任何項目的程式
- 單子、README、測試不得出現任何客戶、主機、業務名詞（公開 repo）

實際路徑：消費端圖執行 → kit 依宣告加 header、算 timeout → 閘道 → 429 時 kit 丟超載類；逾時時 kit 關連線、丟逾時類；消費端呼叫 submit → 注入的轉接派工作
寫入端：LLM 工廠（header 與 timeout）、`llm_errors`（分類）、圖執行入口（剩餘時間）、submit 轉接（步 0 寫出函式名）
驗收分派：執行者自驗
手冊：不適用（理由：kit 開發者文件，README 即是）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：假伺服器回 429 帶 `Retry-After: 3`，消費端收到超載類、帶 3 秒，假伺服器只收到 1 次請求。會紅：SDK 或 kit 自動重試
2. 測試：圖宣告 `sheddable`、某節點宣告 `critical`，該節點的請求帶 `critical`，其他節點帶 `sheddable`；都沒宣告時不帶 header
3. 測試：整張圖時限 2 秒，第一個節點用掉 1.5 秒，第二個節點的模型呼叫 timeout 不超過 0.5 秒；假伺服器在逾時後看到連線關閉。會紅：只看節點時限，或沒關連線
4. 測試：逾時、超載、一般模型錯誤是三個不同類
5. 測試：注入行程內轉接，submit 的工作被執行且收到參數；Celery 轉接用 eager 模式跑一次
6. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定，執行 session 不打。
技術 skill：`python-expert`

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 20:42 session-window：派出 backend-ak-overload-deadline
- 20:48 backend-ak-overload-deadline：開工。技術 skill `python-expert` 載不到（本機 skill 清單與 repo `.claude/` 都沒有這份），照 repo 既有慣例寫

### 步 0

- `llm_errors.classify_failure()`：429 → `RATE_LIMITED`；503 與其他 5xx、`APIConnectionError`（含其子類 `APITimeoutError`）→ `UNAVAILABLE`；不帶 `Retry-After`；逾時與「連不上」不分
- LLM 工廠：`build_llm()` 的 `ChatOpenAI(timeout=spec.timeout, max_retries=1 或 spec 值)`；`via_gateway()` 固定 `max_retries=1`；autoconfig 讀 `LLM_TIMEOUT`（預設 60）、`LLM_MAX_RETRIES`。openai SDK（鎖檔 3.65，底層 httpx2）對 429、5xx、逾時、連線錯誤都會重試，只有回應帶 `x-should-retry: false` 時不重試；SDK 送出時丟出的 `OpenAIError` 子類原樣往外丟、不重試
- 圖或節點層級的時限：沒有。`IntentRouter._stream` 只有 heartbeat 的 `wait_for(queue.get())`，不限圖的總時間
- 送 header 的位置：LLM 沒有任何自訂 header；MCP 的身分 header 在 `mcp_protocol`
- 寫入端函式（預定）：`dev.contracts.inference.call_policy()`／`with_call_policy()`（宣告優先序與時限，ContextVar 往下傳）；`dev.infra.llm_policy`（httpx 事件鉤子加 header、改逾時、時限已過就擋、429/503 標不重試；`ChatOpenAI` 子類在非同步路徑用 `asyncio.timeout` 中止並翻譯錯誤）；`dev.infra.llm_errors.to_inference_error()`；`dev.contracts.submit.TaskSubmitter` 與 `dev.infra.submit.InProcessSubmitter`、`CelerySubmitter`
- 20:55 backend-ak-overload-deadline：實作完成，3.11 與 3.14 全套綠、pre-commit 綠。驗收 1～5 的測試在 `tests/test_inference_policy_end_to_end.py`（假伺服器走真的 TCP，數請求次數、看連線關閉）、`infra/tests/test_infra_submit.py`、`chat/tests/test_chat_turn_policy.py`。突變檢查：關掉 `x-should-retry` 標記、時限改成只看節點自己，對應的 3 個測試會紅
- 暫定：換出來的錯誤類同時是原本的 openai 例外（例 429 → 同時是 `InferenceOverloaded` 與 `openai.RateLimitError`）。理由：照「不帶設定時行為不變」，原本 `except openai.*` 的消費端不必改
- 暫定：submit 是 autoconfig 的選用第六樣，沒設 `SUBMIT_BACKEND` 就不組、不報缺值，不加進 `PARTS`。理由：加進去的話，沒設的消費端升級後會缺值起不來
- 暫定：`IntentRouter` 加 `inference_priority`、`turn_timeout_s`，當整張圖這一層的宣告；其他執行入口用 `with call_policy(...)` 包住 `ainvoke`。aegra 這類由伺服器呼叫圖的情況，消費端包不到 `ainvoke`，只能在節點宣告，整張圖這一層要另開單
- 21:03 backend-ak-overload-deadline：diff 審查（唯讀子代理；`python-expert` 載不到，用一般 Python 正確性標準審）找到兩項，都已修正並補測試：(1) 重要：自帶 http client 後，設了 `OPENAI_PROXY` 的環境裡 `ChatOpenAI` 建構會失敗 → 改成取出 langchain-openai 預設的代理交給 client，並傳 `openai_proxy=None`；(2) 小：同步串流的段與段之間沒查時限 → 每段之間檢查。其餘六項（SDK 重試迴圈與鉤子、取消語意、動態例外類、ContextVar 傳遞、autoconfig、向後相容）查過或實驗過，沒有問題
- 21:06 session-window：結案 backend-ak-overload-deadline @ be4d50b
