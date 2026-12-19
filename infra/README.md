# dev-infra

agent 端接外部資源的轉接：JWT 驗證、Postgres checkpointer、LLM 建構、MCP client、log 接線，以及把這五樣照環境變數組好的自動配置層。

## 注入什麼

核心模組都由呼叫端給設定值，不讀環境變數、不留模組級全域。只有自動配置層 `dev.infra.autoconfig` 讀環境變數，見下一節。

| 模組 | 呼叫端給 | 得到 |
|---|---|---|
| `dev.infra.security` | 密鑰、租戶與使用者的 claim 名稱 | `JwtVerifier.verify_bearer`，可直接當 `build_copilot_router(verify_token=...)` |
| `dev.infra.checkpointer` | 連線字串、選用的 `schema`、`warn_bytes` | `open_postgres_checkpointer()`：有連線池與探活、寫入過大會記 warning 的 `AsyncPostgresSaver`（`SizeWarningPostgresSaver`） |
| `dev.infra.llm_spec` | `LlmSpec`（provider、模型、金鑰） | `build_llm()`：純函式，每次造新的 |
| `dev.infra.llm_factory` | 各角色的 `LlmSpec`、閘道位址 | `LlmRoles`（依角色快取）、`via_gateway()` |
| `dev.infra.llm_guard` | 遮罩器、輸出檢查 | `ModelGuard`：送出前遮個資、回來後檢查並還原，包在模型物件上，見「模型呼叫的護欄」 |
| `dev.infra.llm_fake` | 無 | `FakeToolCallingModel`：不碰網路，回呼叫第一個綁定工具的 tool call |
| `dev.infra.llm_errors` | openai 的例外 | `to_inference_error()`：換成設定錯、超載、逾時、一般模型錯誤四類；`classify_failure()`：對到 `LlmFailure`（限流、連不上），認不得回 `None` |
| `dev.infra.llm_policy` | 無（`build_llm()` 自動套上） | `PolicyChatOpenAI`：讀優先序與時限宣告、429/503 與閘道設定錯不重試、錯誤換成 kit 的錯誤類 |
| `dev.infra.submit` | 工作函式，或 `Celery` app | `InProcessSubmitter`、`CelerySubmitter`：`dev.contracts.submit.TaskSubmitter` 的兩個轉接 |
| `dev.infra.mcp_protocol` | MCP 位址、逾時、選用的 header、`trace_meta` 與 `identity` | `McpProtocolClient`：走 MCP 協定的 `list_tools()` / `list_tool_defs()` / `call_tool()`，失敗一律 `McpCallFailed` |
| `dev.infra.mcp_factory` | 各伺服器的 `McpServerSpec`、閘道位址、取身分的 callable | `McpServers`（依名稱快取）、`via_mcp_gateway()` |
| `dev.infra.mcp_client` | 端點位址、選用的 `on_fallback` | `McpClient`：對自訂端點 `POST {"name", "arguments"}`（不是 MCP 協定），帶 circuit breaker 的 `call()` / `query()` |
| `dev.infra.log` | logger 名稱、等級 | `configure_logging()`：服務 logger 設等級，loguru 轉進 `<名稱>.kit` |

checkpoint 表要放在獨立 schema 時傳 `open_postgres_checkpointer(url, schema="agent_cp")`：會先建 schema（`setup=False` 時不建），連線池每條連線的 search_path 指向它。名稱只收 `[a-z_][a-z0-9_]*`；連線字串已在 `options` 設 search_path 又給 `schema` 會 `ValueError`。

### checkpoint 寫入大小警告

LangGraph 每一步都把整個 state 寫進 checkpoint。批次項目全文、檢索回來的原文段落、工具回傳的大筆資料這類會隨輸入成長或單筆很大的資料放進 state，不會有任何錯誤，只會讓 checkpoint 表越長越大、每一步越來越慢。所以 checkpointer 量每次寫入的位元組數，超過門檻記一筆 warning：

```
[Checkpointer] 單次寫入 300589 bytes 超過門檻 262144 bytes（checkpoint，thread_id=t-1，checkpoint_ns=''，node=-，最大：(checkpoint 內聯)=300589）；大資料放儲存層，state 只放 id
```

- 量兩種寫入：`checkpoint` 是每一步的 checkpoint（`aput`），`writes` 是各任務的寫入（`aput_writes`，含 `Send` 展開的平行分支，`node` 是寫入的節點，取不到時是 `-`）。「最大」列出佔最多的通道；`(checkpoint 內聯)` 是 checkpoint 表 JSONB 欄裡的短值（字串、數字）與 metadata
- 量的是實際送進資料庫的序列化結果，不另外再序列化一次；中文一字算三個位元組
- 只記 log，不擋寫入、不截斷 state；量測本身出錯會吞掉記 debug，寫入照常
- 門檻：`open_postgres_checkpointer(url, warn_bytes=...)`，或 `autoconfigure()` 的 `CHECKPOINT_WARN_BYTES`。預設 256 KiB（`262144`），`0` 關閉
- 自己用 `SizeWarningPostgresSaver(conn)` 建、不經 `open_postgres_checkpointer` 時，JSONB 欄量不到，只量 blob 與 writes

看到這筆警告：把大資料寫進儲存層（資料庫、物件儲存），state 只放它的 id，節點要用時再用 id 讀；`Send` 給分支的也只帶 id。不要靠調高門檻讓警告消失。

`McpProtocolClient` 的 trace context 經 `params._meta` 帶到 server：行程有 OpenTelemetry 的當前 span 時 `mcp` SDK 自己寫 traceparent；沒有 OpenTelemetry 的呼叫端傳 `trace_meta=lambda: {"traceparent": ...}`。

## MCP 照 LLM 的方式注入

組裝根建好具名的 MCP 伺服器交給 agent，agent 只拿注入好的客戶端，不自己連伺服器。

| | LLM | MCP |
|---|---|---|
| 一個的規格 | `LlmSpec` | `McpServerSpec`（位址、逾時、固定 header） |
| 閘道 | `LlmGateway(url, api_key)` | `McpGateway(url, api_key)` |
| 改指向閘道 | `via_gateway(spec, gateway=, alias=)`：換位址、模型名、金鑰 | `via_mcp_gateway(spec, gateway=, route=)`：位址換成 `{閘道}/{route}`，`Authorization` 換成閘道的，其他 header 不動 |
| 依名稱快取 | `LlmRoles({角色: spec}).get(角色)` | `McpServers({名稱: spec}, identity=...).get(名稱)` |
| 沒有閘道 | 原樣直連 | 原樣直連 |
| 重試 | agent 一次（`max_retries=1`），其餘在閘道 | 全在閘道；kit 只有逾時 |
| 每次呼叫帶 | trace（callbacks） | trace（`trace_meta`）與使用者身分（`identity`） |
| 失敗 | `classify_failure()` | `McpCallFailed` |

```python
from dev.infra.mcp_factory import McpGateway, McpServers, McpServerSpec, via_mcp_gateway
from dev.infra.mcp_protocol import McpIdentity

gw = McpGateway(url=settings.mcp_gateway_url, api_key=settings.mcp_gateway_key)
servers = McpServers(
    {
        "github": via_mcp_gateway(McpServerSpec(url=settings.github_mcp_url), gateway=gw, route="github"),
        "drive": McpServerSpec(url=settings.drive_mcp_url, headers={"Authorization": f"Bearer {settings.drive_token}"}),
    },
    identity=lambda: current_identity.get(),  # 項目自己的 ContextVar，每一輪開頭 set
)
result = await servers.get("github").call_tool("search", {"q": "..."})
```

**身分**：`identity` 是每次呼叫前取一次的 callable，回 `McpIdentity(user_id, tenant_id)` 或 `None`。值經 HTTP header `X-User-Id`、`X-Tenant-Id` 送出；沒有身分就不帶，固定 header 裡寫死的這兩個也會拿掉。身分從哪來由項目決定，kit 不讀帳號模型：常見做法是在每一輪開頭把 `verify_bearer()` 回的 `user_id`、`tenant_id` 放進項目自己的 `ContextVar`。不要用模組層的一般變數存「當前使用者」，並行的兩輪會互相蓋掉。快取的 client 只存 callable，不存身分值。單次呼叫也可以直接給：`call_tool(..., identity=McpIdentity(...))`。

**唯讀宣告**：`list_tool_defs()` 回 `McpTool`，`annotations` 是 server 給的原樣（MCP 規格的鍵名，例 `readOnlyHint`），不另立標記；`list_tools()` 照舊回 OpenAI 的 function 格式。

**什麼交閘道、什麼留在領域**

| 交閘道 | 留在領域 |
|---|---|
| 這個人能不能叫這個工具（每個人、每個工具的授權） | 要看業務資料才知道的規則：例「負責人只看自己項目的資料」，閘道不知道誰負責哪個項目，要領域判斷後才決定呼叫的參數或要不要呼叫 |
| 重試與限流 | 工具結果怎麼解讀、要不要追問使用者 |
| 稽核：誰在什麼時候叫了什麼工具 | 這一輪的業務紀錄（寫進項目自己的資料） |
| 上游伺服器的憑證（PAT 等） | 身分從哪來（JWT、session） |

Google GenAI 是選用安裝：`dev-infra[google]`。MCP 協定客戶端也是：`dev-infra[mcp]`（`mcp` SDK 硬相依 opentelemetry-api，不放進必裝）；沒裝時自動配置層照樣能組其他四樣，MCP 要關掉或由引用端給物件。

## 自動配置

`autoconfigure()` 照下表的環境變數組好五樣，交回 `Infra(llm, mcp, checkpointer, jwt, log)`，全部 MCP 伺服器在 `Infra.mcp_servers`：

- 引用端傳了物件（`autoconfigure(llm=my_llm)`），那一樣不讀環境變數，原樣交回；MCP 傳 `mcp` 或 `mcp_servers` 任一個都算
- 要帶使用者身分時傳 `autoconfigure(mcp_identity=...)`，從環境變數組的每個 MCP 伺服器都用它；同時傳 `mcp` 或 `mcp_servers` 會 `ValueError`（那些自己帶 `identity`）
- 要讓從環境變數組的模型帶護欄時傳 `autoconfigure(llm_guard=...)`；同時傳 `llm` 會 `ValueError`（那個先自己 `wrap`）
- 各樣可單獨關：`autoconfigure(disable={"mcp"})` 或 `MCP_ENABLED=0`。關掉的那樣是 `None`，也不報缺值
- 缺值與不合法的值一次列全，丟 `InfraConfigError`，服務起不來
- 組好後經 loguru 印一次生效設定表：每一樣的來源（環境變數／引用端物件／關閉）與值；API key、JWT secret 只印 `***`，連線字串的密碼遮掉

| 樣 | 環境變數 | 必填 | 預設 |
|---|---|---|---|
| 全部 | `LLM_ENABLED`、`MCP_ENABLED`、`CHECKPOINT_ENABLED`、`JWT_ENABLED`、`LOG_ENABLED` | | `1`（`0`、`false` 關掉） |
| LLM | `LLM_FAKE` | | `0`；`1` 時用 `FakeToolCallingModel`，不讀其他 `LLM_*` |
| | `LLM_MODEL` | 是 | |
| | `LLM_API_KEY` | 是 | |
| | `LLM_PROVIDER` | | `openai_compatible`（另有 `google_genai`） |
| | `LLM_BASE_URL` | | provider 預設 |
| | `LLM_TEMPERATURE` | | `0.3` |
| | `LLM_TIMEOUT` | | `60`（秒） |
| | `LLM_MAX_RETRIES` | | provider 預設（`openai_compatible` 為 1） |
| | `LLM_RETRY_OVERLOADED` | | `0`：429、503 不重試；`1` 交回 SDK 照 `LLM_MAX_RETRIES` 重試 |
| MCP | `MCP_URL` | `MCP_URL` 與 `MCP_SERVERS` 至少一個 | 組成名為 `default` 的伺服器，一律直連；`Infra.mcp` 就是它 |
| | `MCP_TIMEOUT` | | `10`（秒）；也是各伺服器逾時的預設 |
| | `MCP_SERVERS` | | 具名伺服器，逗號分隔（例 `github,drive`）；名稱小寫英數與底線，`default`、`gateway`、`gateway_api_key` 保留 |
| | `MCP_GATEWAY_URL` | | 不設＝不走閘道；設了時 `MCP_SERVERS` 的伺服器預設經閘道 |
| | `MCP_GATEWAY_API_KEY` | 設了 `MCP_GATEWAY_URL` 時是 | |
| | `MCP_<名稱>_URL` | 直連時是 | 經閘道時可不設 |
| | `MCP_<名稱>_TOKEN` | | 直連時送 `Authorization: Bearer`；經閘道時不送 |
| | `MCP_<名稱>_TIMEOUT` | | `MCP_TIMEOUT` |
| | `MCP_<名稱>_GATEWAY` | | `1`；`0` 時這一個直連 |
| | `MCP_<名稱>_ROUTE` | | 名稱；閘道上的路由，位址是 `{MCP_GATEWAY_URL}/{路由}` |
| checkpointer | `CHECKPOINT_DB_URL` | 是 | |
| | `CHECKPOINT_SCHEMA` | | 不設（連線的 search_path） |
| | `CHECKPOINT_SETUP` | | `1`（建表與 schema；`0` 由 migration 負責） |
| | `CHECKPOINT_POOL_MAX_SIZE` | | `10` |
| | `CHECKPOINT_WARN_BYTES` | | `262144`（256 KiB）；單次寫入超過就記 warning，`0` 關閉 |
| JWT | `JWT_SECRET` | 是 | |
| | `JWT_TENANT_CLAIMS` | | `tenant_id`（逗號分隔，依序取第一個有值的） |
| | `JWT_USER_CLAIMS` | | `sub` |
| log | `LOG_NAME` | 是，`autoconfigure(log_name=...)` 給了就不讀 | |
| | `LOG_LEVEL` | | `INFO` |
| | `LOG_BRIDGE_LOGURU` | | `1`（loguru 轉進 `<LOG_NAME>.kit`） |
| submit（選用） | `SUBMIT_BACKEND` | | 不設＝不組、不報缺值；`inprocess` 或 `celery` |
| | `CELERY_BROKER_URL` | `celery` 時是 | |
| | `CELERY_RESULT_BACKEND` | | 不設（不存結果） |
| | `SUBMIT_QUEUES` | | 佇列類別對到實際佇列：`類別=佇列`，逗號分隔；不設照 Celery 路由 |

LLM 經 `llm_spec.build_llm()`、checkpointer 經 `open_postgres_checkpointer()`、JWT 經 `JwtVerifier`、MCP 經 `McpServers` 與 `McpProtocolClient`、log 經 `configure_logging()`，不另寫一套。只要檢查設定、不組物件時用 `resolve_settings()`。

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

from dev.chat import IntentRouter, build_copilot_router
from dev.infra.autoconfig import autoconfigure


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with autoconfigure(log_name="my_service", disable={"mcp"}) as infra:
        app.state.infra = infra
        app.state.agent = IntentRouter(flows=..., default_flow=..., checkpointer=infra.checkpointer)
        yield


app = FastAPI(lifespan=lifespan)
```

submitter 傳 `autoconfigure(submitter=...)` 就原樣交回。`SUBMIT_BACKEND=inprocess` 時用 `submit_handlers={"工作名稱": 函式}` 在行程內同步執行；`celery` 時造一個 `Celery` app（名稱用 log 名稱）。結果在 `Infra.submitter`，沒設就是 `None`。

`verify_token` 要在建 router 時給，而 `infra` 在 lifespan 裡才有：傳 `verify_token=lambda r: r.app.state.infra.jwt.verify_bearer(r)`。

## 超載、優先序與時限

`build_llm()` 造的 OpenAI 相容模型（含 `via_gateway()` 改指向閘道的）都套上這一節的行為。Google GenAI 沒有。

**錯誤類**（定義在 `dev.contracts.inference`，`dev.chat` 也能 import）

| 類 | 什麼時候 | 帶什麼 | 該怎麼辦 |
|---|---|---|---|
| `InferenceMisconfigured` | 閘道回的設定錯：503 純文字 `no backends available`、404 純文字 `route not found` | `detail`（閘道原文）、`status_code` | 立即失敗，通知維運。部署設定對不上（例：只改了 picker 的位址、沒重新產出閘道設定；base URL 或路徑錯），重試不會好；kit 一律不重試 |
| `InferenceOverloaded` | 其他 429、503 | `retry_after`（`Retry-After` 或 `retry-after-ms` 的秒數，沒帶是 `None`）、`status_code` | 晚點再來或降級回覆；kit 不自動重試 |
| `InferenceTimeout` | 超過節點、整張圖或 `LlmSpec.timeout` 的時限；閘道的請求時限到了（504 純文字 `request timeout`） | `status_code`（閘道逾時是 504，kit 自己的時限是 `None`） | 不要立刻重試，會再撞同一個上限；kit 不自動重試 |
| `InferenceModelError` | 其他 4xx、5xx、連不上 | `status_code` | 照原本的錯誤處理 |

四類都是 `InferenceError` 的子類，彼此不互為子類。換出來的例外同時是原本的 openai 例外（429 的 `InferenceOverloaded` 仍是 `openai.RateLimitError`，`no backends available` 的 `InferenceMisconfigured` 仍是 `openai.InternalServerError`），原本 `except openai.*` 的程式與 `classify_failure()` 照舊可用。

**怎麼分**：照 infra-kit endpoint-picker README「回應碼」一節的表。同一個 503 有四種意義，只看狀態碼分不出來：

| 回應 | 分辨 | kit 的類 |
|---|---|---|
| 429 picker 飽和 | JSON `error.type` 是 `overloaded`，帶 `Retry-After` | `InferenceOverloaded` |
| 429 vLLM 限流 | JSON，沒有 `Retry-After` | `InferenceOverloaded` |
| 503 picker 全部摘除 | JSON `error.type` 是 `unavailable`，帶 `Retry-After` | `InferenceOverloaded` |
| 503 閘道 | 純文字 `no backends available` | `InferenceMisconfigured` |
| 503 閘道（實例掛了） | 純文字 `connection refused` | `InferenceOverloaded` |
| 503 vLLM | JSON，沒有 `Retry-After` | `InferenceOverloaded` |
| 500 閘道（連不上 picker） | 純文字 `external processing failed` | `InferenceModelError` |
| 504 閘道（請求時限到了） | 純文字 `request timeout` | `InferenceTimeout` |
| 404 閘道 | 純文字 `route not found` | `InferenceMisconfigured` |
| 其他 4xx、5xx | | `InferenceModelError` |

純文字先去頭尾空白再比對。字樣是那張表記的閘道版本實測的，閘道升版時跟著那張表對一次。串流請求在開始前收到錯誤回應，分法相同。

**觀測**：`NodeObserver` 記的 `error.type` 就是上面的類名，儀表板分得出 `InferenceMisconfigured` 與 `InferenceOverloaded`。

**不重試**：openai SDK 預設會照 `max_retries` 重試 429 與 503。kit 在回應加 `x-should-retry: false` 關掉，閘道才不會在超載時收到更多請求。要交回 SDK 重試：`LlmSpec(retry_overloaded=True)` 或 `LLM_RETRY_OVERLOADED=1`。逾時與連不上照舊由 `max_retries` 決定。`InferenceMisconfigured` 不管這個設定都不重試。

**優先序 header**：`x-inference-priority`，值 `critical`、`standard`、`sheddable`。這個名字與值是跟閘道的約定，不得改。沒宣告就不帶，閘道當 `standard` 或依呼叫來源對應。

**宣告**：圖、節點、單次呼叫三層都可以宣告，越內層越優先。時限是截止時刻：內層的時限取「自己的秒數」與「外層剩下的時間」較小者。

```python
from dev.contracts.inference import InferenceOverloaded, InferenceTimeout, call_policy, with_call_policy

builder.add_node("draft", draft)                                                       # 沿用整張圖的
builder.add_node("answer", with_call_policy(answer, priority="critical", timeout_s=10))  # 節點

with call_policy(priority="sheddable", timeout_s=30):                                   # 整張圖
    await graph.ainvoke(state, config)

with call_policy(priority="critical"):                                                  # 單次呼叫
    reply = await llm.ainvoke(messages)
```

用 `IntentRouter` 的話，整張圖這一層給建構參數：`IntentRouter(..., inference_priority="standard", turn_timeout_s=60)`，每一輪開始時起算。

**時限怎麼生效**：每次送出（含 SDK 的重試）前看剩多少時間，已過就不送、直接丟 `InferenceTimeout`；沒過就把這次請求的連線、讀、寫逾時都壓到剩餘時間以內。非同步呼叫（`ainvoke`、`astream`）另外用 `asyncio.timeout` 限總時間，到時取消進行中的請求並關掉那條連線，閘道靠連線關閉通知 GPU 停。同步呼叫（`invoke`、`stream`）只有逐段逾時，串流時每段都沒超過、總時間仍可能超過；要嚴格上限就用非同步呼叫。

## 模型呼叫的護欄

`ModelGuard` 包在模型物件上：送出前把個資換成代號，模型回來後跑輸出檢查，再把代號換回原值。節點照常呼叫模型，不必記得做這件事。不給 `guard` 時行為跟以前一樣。

```python
from dev.infra.llm_guard import COMMON_PATTERNS, ModelGuard, RegexMasker

guard = ModelGuard(masker=RegexMasker({**COMMON_PATTERNS, "PERSON": "測試甲|測試乙"}))
roles = LlmRoles({"agent": spec}, guard=guard)      # 每個角色都帶
llm = guard.wrap(my_llm)                            # 自己建的模型物件，測試替身也一樣
```

`ainvoke`、`astream`、`batch`、`astream_events`、`bind_tools`、`with_structured_output` 與各自的同步版本都經過它。包好之後才能綁工具，綁過的不能再包。

| 遮什麼 | 不遮什麼 |
|---|---|
| 每則訊息的文字，包含 system 與工具結果 | 圖片、聲音、檔案的 base64 內容 |
| 工具呼叫的參數，包含歷史訊息裡的 | 工具宣告與結構化輸出的 schema（程式寫的，不要把個資放進去） |
| 發話者的 `name` | 其他呼叫參數，例 `stop`、`prediction`、`metadata` |
| 工具參數與 JSON 內容裡的數字 | 追蹤與 LLM 快取：它們在護欄外層，記到的是原文 |

- **代號**長得像 `[PERSON_1A2B3C4D]`。同一個 `ModelGuard` 裡，同一個值永遠是同一個代號（前提是遮罩器每次都標成同一類），所以多個角色要共用同一個。對照表每次呼叫新建，呼叫完就丟
- **遮罩器**實作 `dev.contracts.model_guard.Masker`：`mask(text)` 回 `Masked(遮好的文字, {代號: 原值})`，代號的寫法自己定，kit 會換成上面那種。`COMMON_PATTERNS` 只認得 email、手機、身分證號這類看格式就知道的；人名與地址要自己加規則，或接辨識服務。測試用 `FakeMasker({"測試甲": "PERSON"})`
- **JSON 內容**（整段是物件或陣列）解開後逐個值遮，遮罩器看不到欄位名。數字遮到時模型看到的是字串
- **LLM 快取**的鍵含這個 `ModelGuard`，不與沒帶護欄的模型共用；服務重啟後舊的快取不會命中
- **遮罩器失敗**（丟例外、回傳的東西不對）時丟 `MaskingFailed`，模型不會被呼叫。原本的例外接在 `__cause__`，遮罩器不要把原文寫進例外訊息
- 遮罩器是同步的，對每段文字各叫一次；非同步呼叫時在執行緒裡跑。接外部服務時自己設逾時
- 結構化輸出的欄位若限制格式或長度，代號可能不符合，OpenAI 的 `json_schema` 會在還原前就驗證失敗。這類欄位把限制放到還原之後再驗

**輸出檢查**：`ModelGuard(output_checks=[check])`，`check(message)` 沒問題回 `None`，有問題回 `OutputIssue(規則名)`。預設是拒絕，節點收到 `OutputRejected`；`reject=False` 是放行並把規則名記在 `response_metadata["output_issues"]`。檢查看到的是還原前的回應。kit 不附任何規則。掛了輸出檢查後，串流會收齊、檢查過才交出去，使用者看不到逐字出現的效果。

`dev-graphdoc` 看節點手上的模型物件有沒有帶這一層，判護欄「有沒有做」。產生文件的建圖 hook 用假模型時也要 `guard.wrap(...)`，否則顯示沒接上。

## 派背景工作

消費端只認 `dev.contracts.submit.TaskSubmitter`，不 import 佇列套件：

```python
def schedule(submitter: TaskSubmitter, thread_id: str) -> str:
    return submitter.submit("digest.build", {"thread_id": thread_id}, queue="batch")
```

組裝根注入其中一個轉接：

- `InProcessSubmitter({"digest.build": build_digest})`：行程內同步執行，`submit()` 回來時工作已做完，工作丟的例外原樣往外丟。開發與測試用
- `CelerySubmitter(celery_app, queues={"batch": "q-batch"})`：選用安裝 `dev-infra[celery]`。工作在這個行程有註冊就 `apply_async`（`task_always_eager` 會生效），沒註冊用 `send_task` 只送名稱

參數要能序列化，跨行程才送得過去。

## 最小用法（不用自動配置）

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

from dev.chat import IntentRouter, build_copilot_router
from dev.infra.checkpointer import open_postgres_checkpointer
from dev.infra.security import JwtVerifier

verifier = JwtVerifier(secret=settings.jwt_secret, tenant_claims=("tid",), user_claims=("sub",))


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with open_postgres_checkpointer(settings.database_url) as cp:
        app.state.checkpointer = cp
        app.state.agent = IntentRouter(flows=..., default_flow=..., checkpointer=cp)
        yield


app = FastAPI(lifespan=lifespan)
app.include_router(
    build_copilot_router(
        get_agent=lambda r: r.app.state.agent,
        verify_token=verifier.verify_bearer,
        get_checkpointer=lambda r: r.app.state.checkpointer,
        agent_id="assistant",
    ),
    prefix="/agui",
)
```

`settings` 是項目自己的設定物件。
