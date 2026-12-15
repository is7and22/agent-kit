"""MCP 協定客戶端：經 streamable HTTP 走 MCP 的 `tools/list` 與 `tools/call`。

跟 `dev.infra.mcp_client` 不同：那個是對自訂 HTTP 端點 `POST {"name", "arguments"}`，
不是 MCP 協定；本模組用 `mcp` SDK 的 `Client`，server 是任何 MCP server。

位址、逾時、header 都由呼叫端給，本模組不讀環境變數。每次呼叫開一條連線、用完就關：
不留長連線，server 重啟不必重連。

trace context 經 `params._meta` 帶到 server（MCP 不讀 HTTP header 的 traceparent）：

- 呼叫端行程有 OpenTelemetry 的當前 span 時，SDK 自己把 traceparent 寫進 `_meta`
- 沒有 OpenTelemetry 的呼叫端傳 `trace_meta`：每次呼叫前取一次，併進 `_meta`

    client = McpProtocolClient(url="http://mcp.example.test/mcp", timeout=10.0)
    tools = await client.list_tools()          # OpenAI function 格式，給 bind_tools
    result = await client.call_tool("echo", {"text": "hi"})

使用者身分：`identity` 是每次呼叫前取一次的 callable（呼叫端從自己的請求情境取，例如
ContextVar），也可以在 `list_tools()`、`call_tool()` 用 `identity=` 直接給這一次的身分。
身分經 HTTP header（`X-User-Id`、`X-Tenant-Id`）送出，給閘道做每個人、每個工具的授權。
client 只存 callable、不存身分值，所以同一個 client 快取起來給並行的兩輪共用不會串身分。
沒有身分時不帶這兩個 header，不造一個。

所有失敗（連不上、逾時、工具回 `isError`、回的不是結構化結果）都丟 `McpCallFailed`，
呼叫端不必認 SDK 的例外型別。

選用安裝：`dev-infra[mcp]`（`mcp` SDK 硬相依 opentelemetry-api，不放進必裝）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

DEFAULT_TIMEOUT_S = 10.0

TraceMeta = Callable[[], Mapping[str, Any]]

#: 身分經這兩個 HTTP header 送出；閘道依它們做每個人、每個工具的授權
USER_ID_HEADER = "X-User-Id"
TENANT_ID_HEADER = "X-Tenant-Id"


@dataclass(frozen=True)
class McpIdentity:
    """這一輪的使用者身分。值從哪來（JWT、session）是呼叫端的事，kit 不讀帳號模型。"""

    user_id: str | None = None
    tenant_id: str | None = None

    def headers(self) -> dict[str, str]:
        """有值的欄位才出 header；兩個都沒有回空 dict。"""
        out: dict[str, str] = {}
        if self.user_id:
            out[USER_ID_HEADER] = self.user_id
        if self.tenant_id:
            out[TENANT_ID_HEADER] = self.tenant_id
        return out


#: 每次呼叫前取一次，回這一輪的身分；沒有身分回 None
IdentitySource = Callable[[], McpIdentity | None]


@dataclass(frozen=True)
class McpTool:
    """`tools/list` 的一個工具，`annotations` 照 server 給的原樣（MCP 規格的鍵名，例 `readOnlyHint`）。"""

    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]

    def to_openai(self) -> dict[str, Any]:
        """OpenAI 的 function 工具格式（給模型 `bind_tools`），與 `list_tools()` 的一項相同。"""
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.input_schema},
        }


class McpCallFailed(RuntimeError):
    """MCP 連不上、逾時、工具回 isError，或回的結果不是結構化物件。"""


@dataclass(frozen=True)
class McpProtocolClient:
    """對一個 MCP server（streamable HTTP）列工具、呼叫工具。

    - `url`：MCP 端點，例 `http://host/mcp`。空字串在建構時丟 `ValueError`
    - `timeout`：一次呼叫的上限（秒），HTTP 與 MCP 讀取都用它
    - `headers`：每個請求都帶，例 `{"Authorization": "Bearer ..."}`
    - `trace_meta`：每次呼叫前取一次，併進 `params._meta`（例回 `{"traceparent": ...}`）
    - `identity`：每次呼叫前取一次這一輪的使用者身分，送成 header；呼叫時給 `identity=` 則用那個
    """

    url: str
    timeout: float = DEFAULT_TIMEOUT_S
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)  # 常含憑證，不進 repr
    trace_meta: TraceMeta | None = None
    identity: IdentitySource | None = None

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("McpProtocolClient.url 不可為空")
        if self.timeout <= 0:
            raise ValueError(f"timeout 必須為正數（秒），收到 {self.timeout!r}")

    def _meta(self) -> dict[str, Any] | None:
        if self.trace_meta is None:
            return None
        return dict(self.trace_meta()) or None

    def _current_identity(self, identity: McpIdentity | None) -> McpIdentity | None:
        return identity if identity is not None else (self.identity() if self.identity else None)

    def _headers(self, current: McpIdentity | None) -> dict[str, str]:
        """固定 header 加這一次的身分。身分 header 一律先拿掉再依這一次的身分放：
        固定 header 裡寫死的使用者不會冒充成這一輪的身分。"""
        drop = {USER_ID_HEADER.lower(), TENANT_ID_HEADER.lower()}
        out = {k: v for k, v in self.headers.items() if k.lower() not in drop}
        if current is not None:
            out.update(current.headers())
        return out

    def _http(self, identity: McpIdentity | None = None) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(headers=self._headers(identity), timeout=self.timeout)

    def _client(self, http: httpx2.AsyncClient) -> Client:
        return Client(
            streamable_http_client(self.url, http_client=http),
            read_timeout_seconds=self.timeout,
        )

    async def list_tool_defs(self, *, identity: McpIdentity | None = None) -> list[McpTool]:
        """`tools/list` 回的工具，含 server 給的 `annotations`（唯讀宣告 `readOnlyHint` 原樣交出）。"""
        current = self._current_identity(identity)  # 在 try 外取：呼叫端的 identity 出錯是程式問題，不包成 McpCallFailed
        try:
            async with self._http(current) as http, self._client(http) as client:
                result = await client.list_tools(meta=self._meta())  # type: ignore[arg-type]
        except Exception as exc:
            raise McpCallFailed(f"MCP 列工具失敗：{exc!r}") from exc
        return [
            McpTool(
                name=tool.name,
                description=tool.description or "",
                input_schema=tool.input_schema,
                annotations=tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else {},
            )
            for tool in result.tools
        ]

    async def list_tools(self, *, identity: McpIdentity | None = None) -> list[dict[str, Any]]:
        """`tools/list` 回的工具，轉成 OpenAI 的 function 工具格式（給模型 `bind_tools`）。"""
        return [tool.to_openai() for tool in await self.list_tool_defs(identity=identity)]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, identity: McpIdentity | None = None
    ) -> dict[str, Any]:
        """`tools/call`，回工具的 `structuredContent`。"""
        current = self._current_identity(identity)  # 在 try 外取：呼叫端的 identity 出錯是程式問題，不包成 McpCallFailed
        try:
            async with self._http(current) as http, self._client(http) as client:
                result = await client.call_tool(name, arguments, meta=self._meta())  # type: ignore[arg-type]
        except Exception as exc:
            raise McpCallFailed(f"MCP 呼叫 {name} 失敗：{exc!r}") from exc
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            raise McpCallFailed(f"MCP 工具 {name} 回錯誤：{text}")
        if not isinstance(result.structured_content, dict):
            raise McpCallFailed(f"MCP 工具 {name} 沒回結構化結果")
        return result.structured_content
