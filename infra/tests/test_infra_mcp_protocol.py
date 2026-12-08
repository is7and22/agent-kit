"""`dev.infra.mcp_protocol`：對測試內起的 MCP server（SDK 的 MCPServer）走真的 streamable HTTP。"""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Iterator
from typing import Any

import mcp
import pytest
import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from dev.infra.mcp_protocol import McpCallFailed, McpProtocolClient

TRACEPARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"

# 工具收到的 _meta，測試讀它驗 trace context 有沒有帶到 server
seen_meta: list[dict[str, Any]] = []


def _server() -> MCPServer:
    server: MCPServer = MCPServer("test-server")

    @server.tool()
    def echo(text: str, ctx: Context) -> dict[str, str]:
        """回傳收到的文字。"""
        meta = ctx.request_context.meta
        seen_meta.append(dict(meta) if meta else {})
        return {"echo": text}

    @server.tool()
    def boom() -> dict[str, str]:
        """一定失敗。"""
        raise ToolError("工具故意失敗")

    @server.tool(structured_output=False)
    def plain() -> str:
        """回純文字，沒有結構化結果。"""
        return "only text"

    return server


@pytest.fixture(scope="module")
def mcp_url() -> Iterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    app = _server().streamable_http_app()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        threading.Event().wait(0.05)
    assert server.started, "測試用 MCP server 沒起來"
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


def test_uses_sdk_client() -> None:
    # 模組名不叫 mcp.py；這裡確認 import 到的是 SDK，不是自己
    assert hasattr(mcp, "Client")
    assert mcp.__name__ == "mcp"


def test_rejects_empty_url() -> None:
    with pytest.raises(ValueError, match="url"):
        McpProtocolClient(url="")


async def test_list_tools_in_openai_format(mcp_url: str) -> None:
    tools = await McpProtocolClient(url=mcp_url).list_tools()
    by_name = {t["function"]["name"]: t for t in tools}
    assert set(by_name) == {"echo", "boom", "plain"}
    echo = by_name["echo"]
    assert echo["type"] == "function"
    assert echo["function"]["description"] == "回傳收到的文字。"
    assert echo["function"]["parameters"]["properties"]["text"]["type"] == "string"


async def test_call_tool_returns_structured_content(mcp_url: str) -> None:
    result = await McpProtocolClient(url=mcp_url).call_tool("echo", {"text": "hi"})
    assert result == {"echo": "hi"}


async def test_is_error_raises_unified_exception(mcp_url: str) -> None:
    with pytest.raises(McpCallFailed, match="boom.*工具故意失敗"):
        await McpProtocolClient(url=mcp_url).call_tool("boom", {})


async def test_unstructured_result_raises(mcp_url: str) -> None:
    with pytest.raises(McpCallFailed, match="結構化"):
        await McpProtocolClient(url=mcp_url).call_tool("plain", {})


async def test_unreachable_raises_unified_exception() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    client = McpProtocolClient(url=f"http://127.0.0.1:{port}/mcp", timeout=2.0)
    with pytest.raises(McpCallFailed):
        await client.call_tool("echo", {"text": "hi"})
    with pytest.raises(McpCallFailed):
        await client.list_tools()


async def test_trace_meta_reaches_server(mcp_url: str) -> None:
    seen_meta.clear()
    client = McpProtocolClient(url=mcp_url, trace_meta=lambda: {"traceparent": TRACEPARENT})
    await client.call_tool("echo", {"text": "hi"})
    assert seen_meta[-1].get("traceparent") == TRACEPARENT


async def test_ambient_otel_span_reaches_server(mcp_url: str) -> None:
    # 呼叫端有 OpenTelemetry 的當前 span 時，SDK 自己寫 traceparent，不必傳 trace_meta
    seen_meta.clear()
    ctx = SpanContext(
        trace_id=0x0AF7651916CD43DD8448EB211C80319C,
        span_id=0xB7AD6B7169203331,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    with trace.use_span(NonRecordingSpan(ctx)):
        await McpProtocolClient(url=mcp_url).call_tool("echo", {"text": "hi"})
    assert seen_meta[-1].get("traceparent", "").startswith("00-0af7651916cd43dd8448eb211c80319c-")
