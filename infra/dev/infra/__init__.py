"""agent 端接外部資源的轉接：JWT 驗證、Postgres checkpointer、LLM 建構、MCP client。

每個轉接都由呼叫端給設定值（密鑰、連線字串、端點位址），本套件不讀環境變數、
不留模組級全域。模組彼此獨立，各自 import：

    from dev.infra.security import JwtVerifier
    from dev.infra.checkpointer import open_postgres_checkpointer
    from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm
    from dev.infra.llm_factory import LlmGateway, LlmRoles, via_gateway
    from dev.infra.mcp_client import McpClient

套件本身不在 import 時載入這些模組，避免只用其中一個也得裝齊全部的驅動。
"""
