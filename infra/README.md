# dev-infra

agent 端接外部資源的轉接：JWT 驗證、Postgres checkpointer、LLM 建構、MCP client。

## 注入什麼

每個轉接都由呼叫端給設定值，本套件不讀環境變數、不留模組級全域。

| 模組 | 呼叫端給 | 得到 |
|---|---|---|
| `dev.infra.security` | 密鑰、租戶與使用者的 claim 名稱 | `JwtVerifier.verify_bearer`，可直接當 `build_copilot_router(verify_token=...)` |
| `dev.infra.checkpointer` | 連線字串、選用的 `schema` | `open_postgres_checkpointer()`：有連線池與探活的 `AsyncPostgresSaver` |
| `dev.infra.llm_spec` | `LlmSpec`（provider、模型、金鑰） | `build_llm()`：純函式，每次造新的 |
| `dev.infra.llm_factory` | 各角色的 `LlmSpec`、閘道位址 | `LlmRoles`（依角色快取）、`via_gateway()` |
| `dev.infra.mcp_client` | 端點位址、選用的 `on_fallback` | `McpClient`：帶 circuit breaker 的 `call()` / `query()` |

checkpoint 表要放在獨立 schema 時傳 `open_postgres_checkpointer(url, schema="agent_cp")`：會先建 schema（`setup=False` 時不建），連線池每條連線的 search_path 指向它。名稱只收 `[a-z_][a-z0-9_]*`；連線字串已在 `options` 設 search_path 又給 `schema` 會 `ValueError`。

Google GenAI 是選用安裝：`dev-infra[google]`。

## 最小用法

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
