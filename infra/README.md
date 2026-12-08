# dev-infra

agent 端接外部資源的轉接：JWT 驗證、Postgres checkpointer、LLM 建構、MCP client、log 接線，以及把這五樣照環境變數組好的自動配置層。

## 注入什麼

核心模組都由呼叫端給設定值，不讀環境變數、不留模組級全域。只有自動配置層 `dev.infra.autoconfig` 讀環境變數，見下一節。

| 模組 | 呼叫端給 | 得到 |
|---|---|---|
| `dev.infra.security` | 密鑰、租戶與使用者的 claim 名稱 | `JwtVerifier.verify_bearer`，可直接當 `build_copilot_router(verify_token=...)` |
| `dev.infra.checkpointer` | 連線字串、選用的 `schema` | `open_postgres_checkpointer()`：有連線池與探活的 `AsyncPostgresSaver` |
| `dev.infra.llm_spec` | `LlmSpec`（provider、模型、金鑰） | `build_llm()`：純函式，每次造新的 |
| `dev.infra.llm_factory` | 各角色的 `LlmSpec`、閘道位址 | `LlmRoles`（依角色快取）、`via_gateway()` |
| `dev.infra.llm_fake` | 無 | `FakeToolCallingModel`：不碰網路，回呼叫第一個綁定工具的 tool call |
| `dev.infra.llm_errors` | openai 的例外 | `classify_failure()`：對到 `LlmFailure`（限流、連不上），認不得回 `None` |
| `dev.infra.mcp_protocol` | MCP 位址、逾時、選用的 header 與 `trace_meta` | `McpProtocolClient`：走 MCP 協定的 `list_tools()` / `call_tool()`，失敗一律 `McpCallFailed` |
| `dev.infra.mcp_client` | 端點位址、選用的 `on_fallback` | `McpClient`：對自訂端點 `POST {"name", "arguments"}`（不是 MCP 協定），帶 circuit breaker 的 `call()` / `query()` |
| `dev.infra.log` | logger 名稱、等級 | `configure_logging()`：服務 logger 設等級，loguru 轉進 `<名稱>.kit` |

checkpoint 表要放在獨立 schema 時傳 `open_postgres_checkpointer(url, schema="agent_cp")`：會先建 schema（`setup=False` 時不建），連線池每條連線的 search_path 指向它。名稱只收 `[a-z_][a-z0-9_]*`；連線字串已在 `options` 設 search_path 又給 `schema` 會 `ValueError`。

`McpProtocolClient` 的 trace context 經 `params._meta` 帶到 server：行程有 OpenTelemetry 的當前 span 時 `mcp` SDK 自己寫 traceparent；沒有 OpenTelemetry 的呼叫端傳 `trace_meta=lambda: {"traceparent": ...}`。

Google GenAI 是選用安裝：`dev-infra[google]`。MCP 協定客戶端也是：`dev-infra[mcp]`（`mcp` SDK 硬相依 opentelemetry-api，不放進必裝）；沒裝時自動配置層照樣能組其他四樣，MCP 要關掉或由引用端給物件。

## 自動配置

`autoconfigure()` 照下表的環境變數組好五樣，交回 `Infra(llm, mcp, checkpointer, jwt, log)`：

- 引用端傳了物件（`autoconfigure(llm=my_llm)`），那一樣不讀環境變數，原樣交回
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
| MCP | `MCP_URL` | 是 | |
| | `MCP_TIMEOUT` | | `10`（秒） |
| checkpointer | `CHECKPOINT_DB_URL` | 是 | |
| | `CHECKPOINT_SCHEMA` | | 不設（連線的 search_path） |
| | `CHECKPOINT_SETUP` | | `1`（建表與 schema；`0` 由 migration 負責） |
| | `CHECKPOINT_POOL_MAX_SIZE` | | `10` |
| JWT | `JWT_SECRET` | 是 | |
| | `JWT_TENANT_CLAIMS` | | `tenant_id`（逗號分隔，依序取第一個有值的） |
| | `JWT_USER_CLAIMS` | | `sub` |
| log | `LOG_NAME` | 是，`autoconfigure(log_name=...)` 給了就不讀 | |
| | `LOG_LEVEL` | | `INFO` |
| | `LOG_BRIDGE_LOGURU` | | `1`（loguru 轉進 `<LOG_NAME>.kit`） |

LLM 經 `llm_spec.build_llm()`、checkpointer 經 `open_postgres_checkpointer()`、JWT 經 `JwtVerifier`、MCP 經 `McpProtocolClient`、log 經 `configure_logging()`，不另寫一套。只要檢查設定、不組物件時用 `resolve_settings()`。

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

`verify_token` 要在建 router 時給，而 `infra` 在 lifespan 裡才有：傳 `verify_token=lambda r: r.app.state.infra.jwt.verify_bearer(r)`。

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
