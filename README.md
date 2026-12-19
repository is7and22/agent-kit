# agent-kit

LangGraph agent 的共用層：對話端點（AG-UI）、interrupt 與 resume、意圖路由、節點宣告、評估，以及 agent 端接外部資源的轉接（JWT、checkpointer、LLM、MCP client）。沒有業務程式。

本 repo 公開，授權 Apache-2.0。真實的使用者資料、主機位址、網域、帳號、密鑰與任何業務名詞都不得放進來；pre-commit 擋常見的幾種。

## 收什麼

整個 repo 一個版本號，底下是十一個子套件，import 前綴都是 `dev`（命名空間套件）：

| 子套件 | import | 內容 |
|---|---|---|
| `chat/` | `dev.chat` | 執行核心（串流、同步、MCP 三種入口共用，紀錄寫一次）、AG-UI 端點、事件轉換、interrupt 與 resume、對話歷史、thread_id、狀態基底、意圖路由、flow 建構器、對話紀錄的掛點與回饋端點 |
| `contracts/` | `dev.contracts` | 節點與工具的宣告詞彙 |
| `docflow/` | `dev.docflow` | 一批文件產出摘要、結構化欄位與審稿結果的通用工作流：資料模型、12 個可替換部分、組內層圖與實驗外層圖的建構器、儲存層 port、拆節點的實測腳本；業務只寫設定。實測要選用安裝 `[bench]` |
| `eval/` | `dev.eval` | 評估機制；Langfuse 同步是選用安裝 `[langfuse]` |
| `ingest/` | `dev.ingest` | 知識庫建向量：讀檔介面與 Docling 實作、中文後處理、讀檔服務與 client、切段與品質檢查、向量沿用、整組換切塊與刪除同步、檢索、未命中題追查報告（`dev-ingest-trace`）；Docling、Postgres、讀檔服務各是選用安裝 |
| `manifest/` | `dev.manifest` | agent 宣告（manifest）：格式規範、隨套件發布的 JSON Schema、從已編譯圖＋標籤檔產生、版本雜湊、依版本存檔與 `GET /agent/{id}/manifest` 端點 |
| `graphdoc/` | `dev.graphdoc` | 由宣告產生 agent 說明文件的命令列工具，`--check` 比對文件與程式有沒有分岔 |
| `prompts/` | `dev.prompts` | 提示詞成檔、指紋、trace metadata、鎖檔，與推主幹前檢查的命令列 `dev-prompts`（含給項目用的 pre-push hook） |
| `infra/` | `dev.infra` | JWT 驗證、checkpointer、LLM 建構與模型呼叫的護欄（個資遮罩、輸出檢查）、MCP client、log 接線，以及照環境變數組好這幾樣的自動配置層 |
| `record/` | `dev.record` | 對話紀錄與訊號：每一輪的回答、使用者回饋、系統訊號、評估案例，只增不改；Postgres 實作是選用安裝 `[postgres]` |
| `trace/` | `dev.trace` | 開發用：問 agent 一句之後，從 OpenObserve 印一份固定格式的摘要（節點、模型呼叫與 token、工具、錯誤、耗時），命令列 `dev-trace`。唯讀、不呼叫 LLM |

共用層不自己取外部資源，也不依賴任何追蹤套件：LLM、checkpointer、callbacks 都由項目的組裝根注入。整個 repo 只有 `dev.infra.autoconfig` 讀環境變數，它照約定的變數名替組裝根把五樣組好；不用它的項目照舊自己組。

## 架構

kit 夾在執行層與推論層之間：上面是跑 LangGraph 圖的 agent 執行服務與背景工作佇列，下面是推論閘道。

```mermaid
flowchart TB
    caller["呼叫端"]

    subgraph runtime["agent 執行服務（目前 Aegra）"]
        graphA["agent 編排：LangGraph 圖"]
    end

    subgraph worker["背景工作佇列（目前 Celery worker）"]
        graphB["agent 編排：LangGraph 圖"]
    end

    kit["agent-kit<br/>LLM client：帶 x-inference-priority、時限到就斷線、錯誤分類<br/>submit port<br/>節點觀測<br/>Postgres 連線池"]

    subgraph gateway["推論閘道<br/>飽和：sheddable 回 429；全部摘除：立即回 503"]
        agw["agentgateway"]
        picker["endpoint-picker"]
        agw <-->|"ext_proc"| picker
    end

    vllm["vLLM 實例 ×N"]
    pg[("Postgres")]
    obs["觀測（項目注入的追蹤）"]

    caller -->|"HTTP threads/runs，串流"| runtime
    caller -->|"經 submit port 派工"| worker
    runtime --> kit
    worker --> kit
    kit -->|"chat/completions + 優先序 header"| gateway
    agw --> vllm
    picker -.->|"輪詢 /metrics 排隊數"| vllm
    kit -->|"連線池"| pg
    kit -->|"span 欄位，不含對話內容"| obs
```

| 角色 | 負責 | 不負責 | 目前 | 可替換成 |
|---|---|---|---|---|
| agent 編排 | 節點、分支、狀態怎麼往下傳 | 收 HTTP、存執行紀錄、排隊 | LangGraph | 換掉等於重選框架 |
| agent 執行服務 | 收請求、存狀態、串流、中斷後接續、取消 | 分佇列、優先序、背壓、批次 | Aegra | LangGraph 官方平台 |
| 背景工作佇列 | 丟出去的工作、重試、分佇列、限制同時數 | 串流、等人、保存對話狀態 | Celery | Django tasks、Dramatiq、RQ |
| 推論閘道 | 選實例、飽和時拒收低優先序、全部掛掉時快速失敗 | 重試、決定逾時 | agentgateway + endpoint-picker | Gateway API Inference Extension |

換工具只換部署範本與轉接器，圖與節點的程式不動。kit 自己不開 span：節點觀測算出欄位，交給項目注入的追蹤寫上去（`chat/dev/chat/span_fields.py`）。派背景工作的 port 見 [`infra/README.md`「派背景工作」](infra/README.md#派背景工作)。

跨層的三件事，細節只在指過去的地方：

- **逾時**：呼叫端定，閘道不定。圖、節點、單次呼叫怎麼宣告，見 [`infra/README.md`「超載、優先序與時限」](infra/README.md#超載優先序與時限)
- **背壓**：推論閘道負責，kit 只帶優先序、不自動重試。見 infra-kit [`endpoint-picker/README.md`](https://github.com/is7and22/infra-kit/blob/main/endpoint-picker/README.md)
- **錯誤分類**：照 infra-kit 的[「回應碼」表](https://github.com/is7and22/infra-kit/blob/main/endpoint-picker/README.md#回應碼)；kit 的錯誤類與對照見 [`infra/README.md`「超載、優先序與時限」](infra/README.md#超載優先序與時限)

## 版本

照 semver 打 tag（`v0.1.0`）。項目引用時指定 tag，不跟 main。打 tag 由協調決定。

## 引用

```toml
dependencies = [
    "dev-chat @ git+https://github.com/is7and22/agent-kit@v0.1.0#subdirectory=chat",
    "dev-contracts @ git+https://github.com/is7and22/agent-kit@v0.1.0#subdirectory=contracts",
    "dev-prompts @ git+https://github.com/is7and22/agent-kit@v0.1.0#subdirectory=prompts",
]
```

子套件之間的相依（例：`dev-chat` 依賴 `dev-contracts`）在本 repo 裡由 uv workspace 解析；從 git 引用時要把用到的每個子套件都寫出來、指同一個 tag，否則安裝工具會去 PyPI 找，找不到或裝到別人的同名套件。相依關係：`dev-chat` → `dev-contracts`、`dev-manifest`、`dev-prompts`、`dev-record`；`dev-graphdoc` → `dev-chat`、`dev-contracts`、`dev-manifest`、`dev-prompts`；`dev-docflow` → `dev-contracts`、`dev-eval`、`dev-prompts`（`[bench]` 另加 `dev-infra`）；`dev-contracts`、`dev-eval`、`dev-infra`、`dev-ingest`、`dev-manifest`、`dev-prompts`、`dev-record`、`dev-trace` 不依賴其他子套件。

連不到 GitHub 的環境先在能連的地方打成 wheel 帶進去。

項目根目錄不得有 `dev.py` 或帶 `__init__.py` 的 `dev/`，會蓋掉命名空間。

## 支援的 Python

3.11 以上。CI 跑 3.11 與 3.14。

## 開發

uv workspace，十一個子套件各自是一個發行套件。要 Postgres 的測試讀 `AGENT_KIT_TEST_PG_URL`（可建資料庫的帳號；`dev-ingest` 的測試另要 pgvector 擴充），沒設就跳過；CI 起一個帶 pgvector 的 Postgres 跑它們。

```sh
uv sync
uv run pytest
uv run lint-imports   # import 邊界，設定在 .importlinter
uv run mypy
pre-commit run --all-files
```

各子套件的用法見各自的 README。

各類設計問題（能力、架構、資料、治理、驗證、部署與維運）在 kit 裡落在哪個子套件、哪些留給項目：`docs/設計面向對照.md`。

## 提示詞管理（v0.6.0）

項目的提示詞放成 `<名稱>.prompt`，跟程式一起進 git。接法：

1. 放檔：一支一個 `.prompt`，程式用 `dev.prompts.PromptLibrary(目錄).load("aide.system")` 載入
2. trace：交給 `build_react_subgraph(system_prompt=…)` 的自動帶 `prompt.name`、`prompt.sha`；**直接呼叫模型要用 `traced()`，不然 trace 不帶指紋**
3. 登記：根目錄放 `dev-prompts.toml`（提示詞目錄、鎖檔、每支提示詞的評估指令），跑一次 `dev-prompts accept <名稱>` 建鎖檔
4. 加 hook：`.pre-commit-config.yaml` 引用本 repo 的 `dev-prompts-check`，只在推主幹時檢查
5. CI 在主幹加一步 `uv run --no-sync dev-prompts check`，補 `--no-verify` 的漏洞
6. 文件：graphdoc 設定檔的 `prompt_files` 表格陣列登記提示詞檔、`prompt_lock` 指到鎖檔，提示詞段多一欄評估狀態

改了提示詞要推主幹時二選一：`dev-prompts eval <名稱>` 跑評估，或 `dev-prompts accept <名稱>` 直接更新成新版（記為「未評估」）。直接更新由人決定：執行 session 在 `DEV_PROMPTS_ACCEPT=deny` 下跑，要帶 `--approved-by` 才放行。細節見 `prompts/README.md`。

## 相容性變更

### 下一版：印證的過期改看 agent 的輸入指紋

以前多一個 commit，印證就全部過期。現在 graphdoc 的 facts JSON 多 `inputs` 與 `inputs_fingerprint`（agent 的程式、提示詞、設定檔、用到的 kit 內容），印證檔多 `inputs_fingerprint`，兩者不同才算過期。既有欄位不變，markdown 不變。見 `graphdoc/README.md`「輸入指紋」。

升級步驟：

1. 重產文件，`--check` 才會綠。之後 agent 的程式改了任何一行都要重產，以前只有宣告或圖變了才要
2. 會影響 agent 而產生器看不到的檔（執行時讀的資料檔、`uv.lock`）列進 `graphdoc.toml` 的 `extra_inputs`
3. facts JSON 進版控，跑 `graphdoc-evidence` 的 CI 要有完整的 git 歷史（`fetch-depth: 0`）
4. 文件頁改比兩個 `inputs_fingerprint`。任何一邊沒有這個欄位時照舊比 commit

### 下一版：模型呼叫的護欄（個資遮罩、輸出檢查）

新增 `dev.infra.llm_guard.ModelGuard`，`LlmRoles` 多選填的 `guard`，`autoconfigure` 多選填的 `llm_guard`。都不給時模型的行為不變。見 `infra/README.md`「模型呼叫的護欄」。

graphdoc 的護欄檢查點會看節點的模型物件有沒有帶這一層。以前顯示「未宣告」、而節點裡看得到模型物件的，現在顯示「沒接上」。文件要重產一次，`--require-declared` 擋的範圍不變。有宣告或有注入 `turn_interceptors` 的結論不變；例外是只有部分模型物件帶護欄層，一律是「沒接上」。

### 下一版：引用查核（`dev.chat.citation`）

新增 `CitationGate` 節點，交出回答前查核每條依據在不在這次執行取到的來源裡，見 `chat/README.md`「引用查核」。沒掛的 agent 執行時行為不變。

- 紀錄的 `evidence` 每項多一個選填鍵 `check`（`{found, reason?, action?}`），只有掛了查核的 agent 會寫。存法不變（jsonb），不必跑 `setup()`。讀取端遇到沒有 `check` 的項目，意思是沒有查核過
- graphdoc 的幻覺檢查點：沒掛查核、也沒宣告的 agent，從「未宣告」改成「沒接上」，文件要重產一次，`--check` 才會綠。`--require-declared` 擋的範圍不變

### 下一版：graphdoc 的檢查點分成「有沒有做」與「做對沒有」

有沒有做改從程式結構推，推不出才看宣告；做對沒有由測試與評估的結果印證，另產一份印證檔。做法見 `graphdoc/README.md`「檢查點：有沒有做、做對沒有」。

facts JSON 的 `checkpoints` 多 `items`、`rules`、`conflicts`，節點 `cells` 的每一格多 `structure`。舊欄位（`non_node`、`not_applicable`、`partial`、`cells` 的 `state` 與 `reason`）內容不變，讀取端升完之前都保留。`undeclared` 只會變少：從程式推得出的檢查點不再算未宣告，所以 `--require-declared` 不會因此多擋。`dev.eval` 的報告多 `commit`，每筆結果多 `checkpoints`、`assertions`。

升級步驟：

1. 重產文件。markdown 的檢查點移到階段之後，`--check` 在重產之前是紅的
2. 看新的檢查點表。用 `IntentRouter` 而沒注入 `intent_classifier`、`turn_interceptors` 的，意圖識別、信心分數、護欄會從「宣告」變成「沒接上」；有注入而文件顯示沒接上，是建圖 hook 沒把它傳進去，在 hook 補上替身
3. `enforces`、`@requires_capability`、`@implements` 單獨出現時顯示「宣告，未由結構保證」。要變成有接上，改用 kit 的能力（`grant`、`EntityExtractor`），或登記 `structure_rules`
4. 讀取端改讀 `checkpoints.items`，有印證檔時合併顯示。`structure` 是 `wired` 不能單獨顯示成通過
5. 測試加 `@pytest.mark.checkpoint`、評估案例加 `metadata.checkpoints`，CI 加一步 `graphdoc-evidence`

### 下一版：graphdoc 文件開頭多四段

文件最前面多「一句話」「脈絡」「階段」「各階段的節點」，facts JSON 多 `context`、`pattern`、`stages`、`kind_conflicts`，節點多 `kind`、`kind_source`、`prompts`。既有段落與欄位不變。產出文件要重產一次，`--check` 才會綠。`graphdoc.toml` 多五個選填的宣告，不寫也產得出來，見 `graphdoc/README.md`「由粗到細的四段」。

### 下一版：紀錄的自訂明細（`detail`）、使用者訊息的附檔

`submit_record_part` 多一個選填參數 `detail`（JSON object，格式由 agent 自訂），`answers` 多一欄 `detail`（jsonb），`Answer`、管理端單筆多 `detail`（舊列與沒交的是 `None`／`null`，列表不帶）。`setup()` 會補欄位；`setup=False` 的環境要由 migration 帳號跑一次 `setup()`，或照 `record/README.md`「舊表升級」跑 `ALTER TABLE`。沒補之前回答照寫、只是不帶這一欄（記 warning）。見 `chat/README.md`「自訂明細」。

AG-UI 使用者訊息的 `content` 是陣列時行為變了：以前整段轉成 JSON 字串當提問（base64 會進模型呼叫與紀錄），現在提問只有文字，`document` 用 `dev.chat.attachments.current_attachments()` 取。自己從提問字串解析 JSON 拿檔案的項目要改用它。格式不對、或整則只有圖片、聲音、影片的請求回 422。`content` 是字串的請求不變。`run_mcp_turn`、`TurnInput` 多選填的 `attachments`。見 `chat/README.md`「使用者訊息的附檔」。

### 下一版：新增 `dev-ingest`

只新增子套件，既有子套件的公開介面不變。見 `ingest/README.md`。

### 下一版：依據帶版本、管理端單筆標「此後已改過」

`submit_record_part` 的 `evidence` 每項多收兩個選填鍵 `version`（`{kind, value}`，`kind` 是 `commit`、`updated_at`、`content_hash`）、`readAt`，格式不對當場丟錯；沒帶的舊格式照收。`build_record_admin_router` 多兩個選填參數 `evidence_changed`、`evidence_changed_timeout`（預設 2 秒）。存法不變（jsonb 照存，不加欄位，不必跑 `setup()`）。

管理端單筆的 `evidence` 每項多一個 `changedSince`（`true`、`false`、`null`），沒注入 `evidence_changed` 時一律 `null`。拿單筆 `evidence` 整項比對（例：寫死等於交出的 dict）的讀取端要忽略這個鍵。形狀與用法見 `chat/README.md`「依據的版本」「管理端讀紀錄」。

### 下一版：一輪結果的依據與追問（`evidence`、`clarify`）

`submit_record_part` 多兩個選填參數 `evidence`、`clarify`，`answers` 多兩欄（jsonb）、管理端單筆多 `evidence`、`clarify`（舊列與沒交的是 `null`，列表不帶）。`NewAnswer`、`Answer`、`RecordPart` 多的欄位都帶預設值，既有呼叫照常。`setup()` 會補欄位；`setup=False` 的環境要由 migration 帳號跑一次 `setup()`，或照 `record/README.md`「舊表升級」跑兩行 `ALTER TABLE`。沒補之前回答照寫、只是不帶這兩欄（記 warning）。形狀與用法見 `chat/README.md`「依據與追問」。

### 下一版：Routing 的開放出口、manifest 格式升到 2 版

新增 `dev.chat.open_exit.build_react_open_exit`，見 `chat/README.md`「Routing 的開放出口」。既有公開函式的簽名與行為不變。

manifest 的節點宣告多一個選填的 `metadata.open_exit`，`schemaVersion` 從 `1` 升到 `2`：新產的 manifest 一律帶 `2`，沒用開放出口的 agent 也一樣（`version` 雜湊不含 `schemaVersion`，內容沒變的 agent 版本雜湊不變）。驗證同時收 `1` 和 `2`，存檔裡的 1 版照樣讀得回來。拿 `manifest.schema.json` 產型別的前端要重產；寫死 `schemaVersion === 1` 的讀取端要改成也收 `2`。

### 下一版：`submit_record_part` 多一個選填的 `answer`

只加帶預設值的參數，既有呼叫照常；不交 `answer` 時回答欄照 v0.13.1（只收 text 事件）。以 interrupt 結束的一輪要在回答欄存卡片上那句話時，節點在 `interrupt()` 前交 `answer`。

### 下一版：agent 交紀錄的一部分（`dev.chat.record_part`）、人的決定進紀錄

`answers` 多兩欄 `interrupt_ids`、`decision`（jsonb）：`setup()` 會補；`setup=False` 的環境要由 migration 帳號跑一次 `setup()`，沒補之前回答照寫、只是不帶這兩欄。管理端單筆多 `interruptIds`、`decision`。`NewAnswer`、`Answer` 多的兩個欄位都帶預設值。

只新增公開介面：節點呼叫 `submit_record_part(question=, tool_calls=, role=, record=)`，核心合併後寫一筆，見 `chat/README.md`「agent 交的那一部分」。都不交時紀錄與 v0.12.0 相同。唯一看得到的差別在 log：核心入口缺角色、租戶、使用者或對話鍵時那行 error 的前綴從 `[core]` 改成 `[record]`；缺角色的改在一輪結束要寫入時才記（角色可能由 agent 中途交），所以續答被拒（沒有跑圖、本來就不寫）的那一輪不再記這行。

### 下一版：`dev-chat`、`dev-graphdoc` 多依賴 `dev-manifest`

從 git 引用 `dev-chat` 或 `dev-graphdoc` 時，`dev-manifest` 也要寫進 dependencies、指同一個 tag。既有公開介面的簽名不變；`build_copilot_router` 只多了帶預設值的參數（`manifest`、`recording`、`entry_of`、`detail_of`、`sync_endpoint`），都不給時事件與以前逐字相同。標籤檔的解析搬到 `dev.manifest.labels`，`dev.graphdoc.labels` 照舊可用、輸出不變。

### 下一版：`dev-chat` 多依賴 `dev-record`

從 git 引用 `dev-chat` 時，`dev-record` 也要寫進 dependencies、指同一個 tag。只用 `dev-chat`、不接對話紀錄的項目不必裝 `[postgres]`。既有公開介面的簽名不變；`dev.eval.harness.run_all` 改成讀檔後呼叫新的 `run_cases`，行為不變。

### v0.6.0：`dev-chat`、`dev-graphdoc` 多依賴 `dev-prompts`

從 git 引用時，`dev-prompts` 也要寫進 dependencies、指同一個 tag。`LLMIntentClassifier` 的提示詞改從套件內的 `chat.intent_classifier.prompt` 載入，送給模型的文字逐字不變；注入的 `llm` 要是有 `with_config` 的 LangChain Runnable（trace 靠它帶指紋）。graphdoc 的提示詞段多一欄「評估狀態」、「模組」欄改名「來源」，既有的產出文件要重產一次，`--check` 才會綠。

### v0.5.0：`GraphIntrospectable` 只剩一份定義

`dev.chat.declare.GraphIntrospectable` 改為 `dev.contracts.graph.GraphIntrospectable` 的別名，舊 import 路徑照用。語意變了：它現在要求 `graph_nodes()`、`graph_edges()`、`flow_names`。原本只實作 `flow_names`、`get_flow_graph()`、`get_compiled_graph()` 三個成員的類別，`isinstance(x, GraphIntrospectable)` 會從 True 變 False。這類類別改實作新的 `dev.chat.declare.FlowGraphs`（就是原本那三個成員），或補上 `graph_nodes()` 與 `graph_edges()`。`IntentRouter` 兩個都滿足。
