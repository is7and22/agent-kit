"""agent 端接外部資源的轉接：JWT 驗證、Postgres checkpointer、LLM 建構、MCP client、log 接線。

核心模組由呼叫端給設定值（密鑰、連線字串、端點位址），不讀環境變數、不留模組級全域。
模組彼此獨立，各自 import：

    from dev.infra.security import JwtVerifier
    from dev.infra.checkpointer import open_postgres_checkpointer
    from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm
    from dev.infra.llm_factory import LlmGateway, LlmRoles, via_gateway
    from dev.infra.llm_guard import COMMON_PATTERNS, FakeMasker, ModelGuard, RegexMasker
    from dev.infra.llm_fake import FakeToolCallingModel
    from dev.infra.llm_errors import LlmFailure, classify_failure
    from dev.infra.mcp_protocol import McpCallFailed, McpIdentity, McpProtocolClient
    from dev.infra.mcp_factory import McpGateway, McpServers, McpServerSpec, via_mcp_gateway
    from dev.infra.mcp_client import McpClient
    from dev.infra.log import configure_logging

只有自動配置層 `dev.infra.autoconfig` 讀環境變數：照約定的變數名組好 LLM、MCP、
checkpointer、JWT 驗證、log 五樣，核心模組不 import 它（`.importlinter` 守）。

    from dev.infra.autoconfig import autoconfigure

兩個 MCP 客戶端：

- `mcp_protocol.McpProtocolClient`：走 MCP 協定（streamable HTTP 的 `tools/list`、
  `tools/call`），server 是任何 MCP server；trace context 經 `params._meta` 帶過去
- `mcp_client.McpClient`：對自訂 HTTP 端點 `POST {"name", "arguments"}`，不是 MCP 協定；
  帶 circuit breaker 與失敗時的 `on_fallback`

套件本身不在 import 時載入這些模組，避免只用其中一個也得裝齊全部的驅動。
"""
