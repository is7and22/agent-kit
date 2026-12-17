---
type: ticket
status: closed
session: backend-ak-node-observe-fields
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-17T18:17:17
closed_at: 2026-12-17T18:32:01
closed_sha: e26694b
---
# 節點 span 分出等待與執行，帶判斷所需的欄位

主題歸：mini-16 (3)（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：kit 產生節點、模型呼叫、檢索、工具呼叫 span 的地方（`prompts` 的 `traced`、`turn_timing`、`infra` 的 LLM 工廠，以實際位置為準）、`trace`（dev-trace 摘要多印新欄位）、對應測試與 README
契約：不適用（kit 自己的介面；span 屬性名照 OpenTelemetry GenAI 語意慣例，慣例沒有的用 kit 前綴並寫進 README）
對應：賦能（使用者為什麼看不到：給開發與維運在監控介面判斷「慢在等還是慢在做」）
讀取：消費端在 OpenObserve 查 span 屬性；dev-trace 摘要
風險：中（改每個節點的 span；屬性加錯只是多欄位，但漏掉內容過濾會把使用者原文送進監控）
舊版 app 相容：不適用（kit 內部；新增屬性，不改既有屬性名）

authorized: 「只要觀測. 加壓和部屬算一個獨立的. 我覺得應該在監控介面可以有足夠數據做判斷.後台的agent執行紀錄.節點上除了執行時間是否也需要其他訊息」（2026-12-17，使用者對協調 mini-16 (3)）
authorized: 「Tp1999不改.但是 agent kit 要在架構上支持」（2026-12-17，使用者對協調 mini-16 (3)；回「要讓後台在 agent 節點上加這些欄位嗎」）

## 一句話

一次加壓量到某節點 p90 11.5 秒，卻分不出是在排隊等執行空位、在模型服務裡排隊，還是模型真的在生成；三種的改法完全不同。kit 要讓每個節點的 span 自己說清楚這些，消費端不必另寫程式。

## 這一步要改

0. 先盤點（寫進進度「步 0」段）：下表每一項 kit 現在有沒有產生、在哪個 span、屬性名是什麼。已有的不重做
1. 補上沒有的：

| 欄位 | 在哪種 span | 回答什麼 |
|---|---|---|
| 排隊時間：任務排進來到節點開始執行（消費端用佇列時，由消費端傳入排入時間；沒傳就不記） | 根或節點 | 執行空位夠不夠 |
| 模型：模型名、輸入與輸出 token、第一個字的時間（串流時）、結束原因 | 模型呼叫 | 慢在排隊、讀輸入還是生成 |
| 檢索：要求幾筆、回傳幾筆、耗時 | 檢索 | 檢索有沒有退化 |
| 結果：成功或錯誤類別（例外類名，不含訊息原文）、重試次數 | 每個節點 | 錯誤集中在哪個節點 |
| 業務鍵：消費端宣告的關聯編號（例：一通電話、一張單的編號） | 根，往下傳到子 span | 慢的是哪一筆 |

2. 業務鍵由消費端用一個 kit 提供的入口設定（例：invoke 時帶 `correlation_id`），kit 不認得任何項目的鍵名
3. dev-trace 摘要每個節點多印「排隊、執行」兩段與結果；模型呼叫多印第一個字的時間
4. README 列出 kit 產生的所有 span 屬性與意義

## 最容易漏的地方

- 內容不得進 span：使用者原文、prompt、模型輸出、錯誤訊息原文都不記。做成守衛：span 屬性只能是白名單裡的鍵，值型別只允許數字、布林與白名單鍵的字串；多一個鍵測試紅。這條漏了不會有任何錯誤訊息，監控裡就會出現原文
- 第一個字的時間只有串流呼叫量得到；非串流不要記成總時間
- 排隊時間只有消費端知道排入時間，kit 自己推不出來；沒傳時寫「不記」，不要拿節點開始時間代替成 0

## 不要做

- 不做監控面板、不碰任何項目的程式與部署（面板另開單；消費端項目不改，使用者 2026-12-17「Tp1999不改」）
- 單子、README、測試不得出現任何客戶、主機、業務名詞（kit 是公開 repo）

實際路徑：消費端 agent 一次提問 → kit 產生的 span 帶上表欄位 → OpenObserve 查得到 → dev-trace 摘要印出
寫入端：kit 的 span 產生處（步 0 列出每個欄位由哪支函式寫入）
驗收分派：執行者自驗
手冊：不適用（理由：kit 開發者文件，README 即是）
資源：手機 無；頻道 無；併主幹 照收尾規則；閘門 無；等 無

## 驗收

1. 測試：用假佇列傳入排入時間、執行一次，節點 span 的排隊時間等於兩者差；不傳時沒有這個屬性。會紅：拿節點開始時間代替或記 0
2. 測試：串流與非串流各一次模型呼叫，串流的有第一個字的時間且小於總時間，非串流沒有。會紅：非串流記成總時間
3. 守衛測試：一次帶使用者原文的提問跑完，所有 span 屬性的鍵都在白名單、字串值沒有包含原文。會紅：任何 span 多帶 prompt 或輸出
4. 測試：invoke 帶 `correlation_id`，根與所有子 span 都有同值；節點丟例外時該節點有錯誤類別、沒有訊息原文
5. Python 3.11 與 3.14 測試綠、`pre-commit run --all-files` 綠

收尾：照 agent-kit 收尾規則，併 main 並 push；打 tag 由協調決定，執行 session 不打。
技術 skill：`python-expert`

## 落點

（結案時照 dev-checks ticket-format 填）

## 進度
- 18:17 session-window：派出 backend-ak-node-observe-fields
- 18:27 backend-ak-node-observe-fields：步 0 盤點、實作、測試完成，等 diff 審查

### 步 0

kit 本身不產生 span。現有 span 由消費端注入的 OpenTelemetry LangChain instrumentation 從 LangChain callback 產生；kit 只寫 metadata `prompt.name`、`prompt.sha`（`dev.prompts` 的 `traced`），instrumentation 把它放上 span。`turn_timing` 是行程內收集，不寫 span。

| 欄位 | 改前 kit 有沒有 | 改後寫入端 |
|---|---|---|
| 排隊時間 | 沒有 | `NodeObserver.on_chain_start`：`kit.queue.duration_ms`（根、入口節點） |
| 模型名、輸入輸出 token、結束原因 | kit 沒有；instrumentation 有寫 `gen_ai.request.model`、`gen_ai.usage.*`、`gen_ai.response.finish_reasons` | `NodeObserver._llm_start`、`on_llm_end`：同名鍵（值相同） |
| 第一個字的時間 | 沒有 | `NodeObserver.on_llm_new_token`、`on_llm_end`：`kit.llm.time_to_first_token_ms`、`kit.llm.streaming` |
| 檢索要求、回傳筆數 | 沒有（耗時是 span 自身長度） | `NodeObserver.on_retriever_start`、`on_retriever_end`：`kit.retrieval.requested`、`kit.retrieval.returned` |
| 結果、例外類名、重試次數 | kit 沒有；instrumentation 寫 `error.type`，另把 `str(error)` 寫進 status 並 record_exception | `NodeObserver._outcome_of`：`kit.node.outcome`、`error.type`、`kit.node.retries` |
| 業務鍵 | 沒有 | `NodeObserver._start`：`kit.correlation_id`，每個 run 都有 |

### 暫定與協調裁定

- 暫定：kit 不得 import OpenTelemetry，所以欄位經呼叫端注入的 `sink(run_id, attributes)` 寫上 span，消費端要寫幾行 adapter（README 附範例）。單子一句話的「消費端不必另寫程式」做不到。協調同意（18:27 前收到），並加三點：
  1. 白名單守衛的對象改成「kit 經 sink 交出的屬性」。原驗收 3 寫的是「所有 span 屬性」，但 span 上其他屬性是消費端 instrumentation 寫的，kit 管不到，所以做不到；改成驗 sink 收到的屬性
  2. README 寫明消費端關掉內容擷取：`TRACELOOP_TRACE_CONTENT=false`（查該套件 README 的 Privacy 段確認）；錯誤訊息原文由 instrumentation 寫進 status 與 exception 事件，沒有設定可關，標明是消費端責任
  3. 收集器排在 tracer handler 後面時會靜默失效：`test_observer_after_tracer_loses_attributes` 守住
- 暫定：檢索「要求幾筆」在 callback 拿不到 retriever 的 `k`，由呼叫端在 retriever metadata 宣告 `kit.retrieval.requested`
- 暫定：排隊時間只記在根與入口節點（最外層第一步的節點，含重試）；後面的節點是在等前一個節點，記排隊會誤導
- 暫定：模型的重試（SDK `max_retries`）callback 看不到，`kit.node.retries` 只算 LangGraph `RetryPolicy`
- python-expert skill 在這台的 skill 清單與 `~/.claude` 都找不到，寫程式照 repo 既有寫法；審查子代理也先試載，載不到另寫原因
- 用消費端 venv 裡真的 OpenTelemetry SDK 加 instrumentation（in-memory exporter）跑過一次：節點、模型、根 span 都寫上，沒有寫到已結束的 span；外層 `invoke_agent` 是 instrumentation 自己包的，沒有 run id，kit 寫不到（README 寫明）

### 驗收

1. `chat/tests/test_chat_span_fields.py::test_queue_time_is_start_minus_enqueued_and_only_on_entry_node`、`test_without_enqueued_time_no_span_has_queue_time`
2. `test_time_to_first_token_only_when_streaming`
3. `test_sink_only_gets_whitelisted_keys_and_no_user_text`、`test_guard_drops_unknown_keys_and_prose_values`
4. `test_correlation_id_on_every_span_and_error_has_class_only`、`test_retries_count_prior_failed_attempts_of_the_same_step`
5. 3.11 與 3.14 全套 914 passed、pre-commit 綠、mypy 與 lint-imports 綠
- 會紅（把實作改壞各跑一次）：沒傳排入時間記 0、非串流記總時間、多帶 prompt 鍵、錯誤記原文、關聯編號只放根，五種各有測試紅
- 寫入端到讀取端：`tests/test_span_fields_to_trace_end_to_end.py`，sink 寫的屬性照 OpenObserve 攤平後，`dev.trace.summarize` 讀回並印出排隊、執行、結果

### diff 審查

唯讀子代理審 `origin/main..HEAD`。python-expert 子代理也載不到（skill 清單沒有），照一般 Python 慣例與 repo CLAUDE.md 審。它在 .venv 實跑 graph 重現：

- 高：重試鍵讀 `checkpoint_ns`，實際 metadata 是 `langgraph_checkpoint_ns`，`Send` 分出的 task 共用計數 → 已修，`test_send_tasks_count_retries_separately`
- 高：START 接條件邊時 `__start__` 被當節點、拿走入口排隊時間 → 已修（`__` 開頭不算節點），`test_conditional_start_does_not_take_the_entry_queue_time`
- 中：最外層圖吞掉 GraphInterrupt，根記成 success → 已修，有節點 interrupted 時根也是，`test_root_is_interrupted_when_a_node_waits_for_a_person`
- 中：串流消費端提早結束，根記成 error GeneratorExit → 已修，算 cancelled，`test_consumer_stopping_a_stream_early_is_cancelled_not_error`
- 低：入口節點重試的排隊時間含前幾次執行與退避 → 已修，只記第一次嘗試，`test_entry_node_retry_has_queue_time_only_on_first_attempt`
- 低：`on_llm_end` 讀用量出錯時整個 run 欄位丟失 → 已修（finally 一定交出）
- 低：observer 被重用 → 根結束時重設狀態
- 低：推理模型思考片段、關聯編號不要用個資 → 寫進 README
- 不修：平行同步節點時 `_failures` 非原子遞增，只影響計數，一輪一個 observer
- 五條新測試拿修正前的實作跑都紅，修正後全套 920 passed（3.11、3.14），mypy、pre-commit 綠
- 18:31 backend-ak-node-observe-fields：審查意見已修，併 main
- 18:32 session-window：結案 backend-ak-node-observe-fields @ e26694b
