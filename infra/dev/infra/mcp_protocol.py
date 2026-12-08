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


class McpCallFailed(RuntimeError):
    """MCP 連不上、逾時、工具回 isError，或回的結果不是結構化物件。"""


@dataclass(frozen=True)
class McpProtocolClient:
    """對一個 MCP server（streamable HTTP）列工具、呼叫工具。

    - `url`：MCP 端點，例 `http://host/mcp`。空字串在建構時丟 `ValueError`
    - `timeout`：一次呼叫的上限（秒），HTTP 與 MCP 讀取都用它
    - `headers`：每個請求都帶，例 `{"Authorization": "Bearer ..."}`
    - `trace_meta`：每次呼叫前取一次，併進 `params._meta`（例回 `{"traceparent": ...}`）
    """

    url: str
    timeout: float = DEFAULT_TIMEOUT_S
    headers: Mapping[str, str] = field(default_factory=dict)
    trace_meta: TraceMeta | None = None

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("McpProtocolClient.url 不可為空")
        if self.timeout <= 0:
            raise ValueError(f"timeout 必須為正數（秒），收到 {self.timeout!r}")

    def _meta(self) -> dict[str, Any] | None:
        if self.trace_meta is None:
            return None
        return dict(self.trace_meta()) or None

    def _http(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(headers=dict(self.headers), timeout=self.timeout)

    def _client(self, http: httpx2.AsyncClient) -> Client:
        return Client(
            streamable_http_client(self.url, http_client=http),
            read_timeout_seconds=self.timeout,
        )

    async def list_tools(self) -> list[dict[str, Any]]:
        """`tools/list` 回的工具，轉成 OpenAI 的 function 工具格式（給模型 `bind_tools`）。"""
        try:
            async with self._http() as http, self._client(http) as client:
                result = await client.list_tools(meta=self._meta())  # type: ignore[arg-type]
        except Exception as exc:
            raise McpCallFailed(f"MCP 列工具失敗：{exc!r}") from exc
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": tool.input_schema,
                },
            }
            for tool in result.tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """`tools/call`，回工具的 `structuredContent`。"""
        try:
            async with self._http() as http, self._client(http) as client:
                result = await client.call_tool(name, arguments, meta=self._meta())  # type: ignore[arg-type]
        except Exception as exc:
            raise McpCallFailed(f"MCP 呼叫 {name} 失敗：{exc!r}") from exc
        if result.is_error:
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            raise McpCallFailed(f"MCP 工具 {name} 回錯誤：{text}")
        if not isinstance(result.structured_content, dict):
            raise McpCallFailed(f"MCP 工具 {name} 沒回結構化結果")
        return result.structured_content
