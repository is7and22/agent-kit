"""MCP 由 infra 注入：具名伺服器、經閘道、每次呼叫帶這一輪的身分。

替身伺服器走真的 streamable HTTP：一個當閘道（任何路由都收，記下路由），一個當直連的伺服器。
兩者都記下每個請求的路徑與 header，測試拿來比對位址、憑證與身分。
"""

from __future__ import annotations

import asyncio
import contextvars
import os
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from dev.infra.autoconfig import InfraConfigError, autoconfigure, resolve_settings
from dev.infra.mcp_factory import McpGateway, McpServers, McpServerSpec, via_mcp_gateway
from dev.infra.mcp_protocol import McpCallFailed, McpIdentity, McpProtocolClient

GATEWAY_KEY = "gw-test-key-not-real"
DIRECT_TOKEN = "direct-test-token-not-real"


@dataclass
class Seen:
    """替身伺服器收到的請求：路徑與 header（小寫鍵）。"""

    requests: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def paths(self) -> set[str]:
        return {p for p, _ in self.requests}

    def header_values(self, name: str) -> set[str | None]:
        return {h.get(name.lower()) for _, h in self.requests}


@dataclass
class StandIn:
    url: str  # 不含路徑
    seen: Seen


def _server(name: str) -> MCPServer:
    server: MCPServer = MCPServer(name)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    async def whoami(turn: str, ctx: Context) -> dict[str, Any]:
        """回這個請求帶的使用者身分。"""
        await asyncio.sleep(0.05)  # 讓並行的兩輪交錯
        request = ctx.request_context.request
        headers = request.headers if request is not None else {}
        return {"turn": turn, "user": headers.get("x-user-id"), "tenant": headers.get("x-tenant-id"), "server": name}

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def write(text: str) -> dict[str, str]:
        """會寫入的工具。"""
        return {"ok": text}

    return server


def _recording(app: Any, seen: Seen) -> Any:
    """記下路徑與 header，再把路徑改成 /mcp 交給 MCP app：替身閘道任何路由都收。"""

    async def wrapped(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            seen.requests.append((scope["path"], headers))
            scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
        await app(scope, receive, send)

    return wrapped


def _serve(name: str) -> Iterator[StandIn]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    seen = Seen()
    mcp_app = _server(name).streamable_http_app()
    # lifespan 要給原 app（它啟動 session manager）；_recording 只轉 http
    config = uvicorn.Config(_recording(mcp_app, seen), log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        threading.Event().wait(0.05)
    assert server.started, f"替身 MCP server {name} 沒起來"
    yield StandIn(url=f"http://127.0.0.1:{port}", seen=seen)
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def gateway() -> Iterator[StandIn]:
    yield from _serve("gateway")


@pytest.fixture(scope="module")
def direct() -> Iterator[StandIn]:
    yield from _serve("direct")


@pytest.fixture(autouse=True)
def clear_seen(request: pytest.FixtureRequest) -> None:
    for name in ("gateway", "direct"):
        if name in request.fixturenames:
            request.getfixturevalue(name).seen.requests.clear()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith(("LLM_", "MCP_", "CHECKPOINT_", "JWT_", "LOG_")):
            monkeypatch.delenv(name)


ONLY_MCP = {"llm", "checkpointer", "jwt", "log"}


# ── 閘道改寫 ─────────────────────────────────────────────────────────


def test_via_mcp_gateway_swaps_only_url_and_credentials() -> None:
    direct = McpServerSpec(
        url="http://mcp.example.test/mcp",
        timeout=7.0,
        headers={"authorization": "Bearer direct", "X-Client-Version": "2"},
    )
    gw = McpGateway(url="http://gw.example.test/mcp/", api_key="gw-key")
    routed = via_mcp_gateway(direct, gateway=gw, route="/github/")
    assert routed.url == "http://gw.example.test/mcp/github"
    # 直連憑證不送給閘道（大小寫不同也換掉）；非憑證的 header 留著
    assert dict(routed.headers) == {"X-Client-Version": "2", "Authorization": "Bearer gw-key"}
    assert routed.timeout == 7.0


def test_repr_hides_credentials() -> None:
    spec = McpServerSpec(url="http://mcp.example.test/mcp", headers={"Authorization": f"Bearer {DIRECT_TOKEN}"})
    gw = McpGateway(url="http://gw.example.test", api_key=GATEWAY_KEY)
    client = McpServers({"a": via_mcp_gateway(spec, gateway=gw, route="a")}).get("a")
    for obj in (spec, gw, client):
        assert DIRECT_TOKEN not in repr(obj) and GATEWAY_KEY not in repr(obj)


@pytest.mark.parametrize("gw", [None, McpGateway(url="", api_key="")])
def test_no_gateway_returns_direct(gw: McpGateway | None) -> None:
    direct = McpServerSpec(url="http://mcp.example.test/mcp")
    assert via_mcp_gateway(direct, gateway=gw, route="github") is direct


def test_gateway_requires_route_and_key() -> None:
    direct = McpServerSpec(url="http://mcp.example.test/mcp")
    with pytest.raises(ValueError, match="route"):
        via_mcp_gateway(direct, gateway=McpGateway(url="http://gw.example.test", api_key="k"), route="/")
    with pytest.raises(ValueError, match="api_key"):
        via_mcp_gateway(direct, gateway=McpGateway(url="http://gw.example.test", api_key=""), route="github")


def test_servers_cache_and_unknown_name() -> None:
    servers = McpServers({"a": McpServerSpec(url="http://a.example.test/mcp")})
    assert servers.get("a") is servers.get("a")
    assert servers.names() == ("a",) and "a" in servers
    with pytest.raises(KeyError, match="沒有這個 MCP 伺服器"):
        servers.get("b")
    with pytest.raises(ValueError):
        McpServers({})


# ── 驗收 1：兩個具名伺服器，一個經閘道、一個直連 ─────────────────────


async def test_named_servers_reach_own_address_and_credentials(gateway: StandIn, direct: StandIn) -> None:
    gw = McpGateway(url=gateway.url, api_key=GATEWAY_KEY)
    servers = McpServers(
        {
            "github": via_mcp_gateway(McpServerSpec(url=f"{direct.url}/never-used"), gateway=gw, route="github"),
            "drive": McpServerSpec(url=f"{direct.url}/mcp", headers={"Authorization": f"Bearer {DIRECT_TOKEN}"}),
        }
    )
    assert (await servers.get("github").call_tool("whoami", {"turn": "1"}))["server"] == "gateway"
    assert (await servers.get("drive").call_tool("whoami", {"turn": "1"}))["server"] == "direct"

    assert gateway.seen.paths() == {"/github"}
    assert gateway.seen.header_values("authorization") == {f"Bearer {GATEWAY_KEY}"}
    assert direct.seen.paths() == {"/mcp"}  # 經閘道的那個沒有直連
    assert direct.seen.header_values("authorization") == {f"Bearer {DIRECT_TOKEN}"}


async def test_autoconfig_gateway_and_direct_from_env(
    gateway: StandIn, direct: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {
        "MCP_SERVERS": "github,drive",
        "MCP_GATEWAY_URL": gateway.url,
        "MCP_GATEWAY_API_KEY": GATEWAY_KEY,
        "MCP_DRIVE_GATEWAY": "0",
        "MCP_DRIVE_URL": f"{direct.url}/mcp",
        "MCP_DRIVE_TOKEN": DIRECT_TOKEN,
        "MCP_GITHUB_ROUTE": "gh",
    }
    async with autoconfigure(disable=ONLY_MCP, env=env) as infra:
        assert infra.mcp is None  # 沒有舊的 MCP_URL，就沒有 default
        assert infra.mcp_servers is not None and infra.mcp_servers.names() == ("github", "drive")
        await infra.mcp_servers.get("github").call_tool("whoami", {"turn": "1"})
        await infra.mcp_servers.get("drive").call_tool("whoami", {"turn": "1"})
        table = infra.settings.table()
    assert gateway.seen.paths() == {"/gh"}
    assert gateway.seen.header_values("authorization") == {f"Bearer {GATEWAY_KEY}"}
    assert direct.seen.header_values("authorization") == {f"Bearer {DIRECT_TOKEN}"}
    assert GATEWAY_KEY not in table and DIRECT_TOKEN not in table
    assert "github=閘道:gh" in table and "drive=直連:" in table


# ── 驗收 2：並行的兩輪各帶自己的身分 ─────────────────────────────────


async def test_concurrent_turns_carry_own_identity(gateway: StandIn) -> None:
    # 身分放在呼叫端自己的 ContextVar；每個 asyncio task 有自己的一份
    current: contextvars.ContextVar[McpIdentity | None] = contextvars.ContextVar("current", default=None)
    gw = McpGateway(url=gateway.url, api_key=GATEWAY_KEY)
    servers = McpServers(
        {"github": via_mcp_gateway(McpServerSpec(url=gateway.url), gateway=gw, route="github")},
        identity=current.get,
    )

    async def turn(user: str, n: int) -> list[dict[str, Any]]:
        current.set(McpIdentity(user_id=user, tenant_id=f"t-{user}"))
        client = servers.get("github")  # 兩輪拿到同一個快取的 client
        return [await client.call_tool("whoami", {"turn": f"{user}-{i}"}) for i in range(n)]

    first = servers.get("github")
    results = await asyncio.gather(turn("alice", 3), turn("bob", 3), turn("carol", 3))
    assert servers.get("github") is first
    for user, got in zip(("alice", "bob", "carol"), results, strict=True):
        assert {r["user"] for r in got} == {user}
        assert {r["tenant"] for r in got} == {f"t-{user}"}
    assert gateway.seen.header_values("x-user-id") == {"alice", "bob", "carol"}


async def test_no_identity_sends_no_identity_header(direct: StandIn) -> None:
    client = McpProtocolClient(
        url=f"{direct.url}/mcp",
        headers={"X-User-Id": "hardcoded-user"},  # 固定 header 寫死的身分不冒充這一輪
        identity=lambda: None,
    )
    got = await client.call_tool("whoami", {"turn": "1"})
    assert got["user"] is None and got["tenant"] is None
    assert direct.seen.header_values("x-user-id") == {None}


async def test_per_call_identity_overrides_source(direct: StandIn) -> None:
    client = McpProtocolClient(url=f"{direct.url}/mcp", identity=lambda: McpIdentity(user_id="from-source"))
    got = await client.call_tool("whoami", {"turn": "1"}, identity=McpIdentity(user_id="explicit"))
    assert got["user"] == "explicit"
    assert (await client.call_tool("whoami", {"turn": "2"}))["user"] == "from-source"


async def test_identity_source_error_is_not_wrapped(direct: StandIn) -> None:
    def broken() -> McpIdentity | None:
        raise LookupError("呼叫端的程式錯")

    with pytest.raises(LookupError):
        await McpProtocolClient(url=f"{direct.url}/mcp", identity=broken).call_tool("whoami", {"turn": "1"})


async def test_non_ascii_identity_is_unified_failure(direct: StandIn) -> None:
    client = McpProtocolClient(url=f"{direct.url}/mcp", identity=lambda: McpIdentity(user_id="使用者"))
    with pytest.raises(McpCallFailed):
        await client.call_tool("whoami", {"turn": "1"})


async def test_identity_with_given_mcp_is_rejected() -> None:
    servers = McpServers({"a": McpServerSpec(url="http://a.example.test/mcp")})
    with pytest.raises(ValueError, match="mcp_identity"):
        async with autoconfigure(disable=ONLY_MCP, env={}, mcp_servers=servers, mcp_identity=lambda: None):
            pass


async def test_autoconfig_passes_identity_source(direct: StandIn) -> None:
    env = {"MCP_URL": f"{direct.url}/mcp"}
    async with autoconfigure(disable=ONLY_MCP, env=env, mcp_identity=lambda: McpIdentity(user_id="u1")) as infra:
        assert infra.mcp is not None
        assert (await infra.mcp.call_tool("whoami", {"turn": "1"}))["user"] == "u1"


# ── 驗收 3：只設舊的 MCP_URL ─────────────────────────────────────────


async def test_legacy_mcp_url_still_works(direct: StandIn) -> None:
    env = {"MCP_URL": f"{direct.url}/mcp", "MCP_TIMEOUT": "5"}
    async with autoconfigure(disable=ONLY_MCP, env=env) as infra:
        assert isinstance(infra.mcp, McpProtocolClient)
        assert infra.mcp.url == env["MCP_URL"] and infra.mcp.timeout == 5.0
        assert infra.mcp_servers is not None and infra.mcp_servers.names() == ("default",)
        assert infra.mcp_servers.get("default") is infra.mcp
        # resolve_settings() 的引用端照舊讀得到舊的鍵
        assert infra.settings.values["mcp"]["url"] == env["MCP_URL"]
        assert infra.settings.values["mcp"]["timeout"] == 5.0
        assert (await infra.mcp.call_tool("whoami", {"turn": "1"}))["server"] == "direct"


async def test_legacy_mcp_url_is_direct_even_with_gateway(direct: StandIn) -> None:
    env = {"MCP_URL": f"{direct.url}/mcp", "MCP_GATEWAY_URL": "http://gw.example.test", "MCP_GATEWAY_API_KEY": "k"}
    async with autoconfigure(disable=ONLY_MCP, env=env) as infra:
        assert infra.mcp is not None and infra.mcp.url == env["MCP_URL"]


async def test_given_servers_returned_as_is() -> None:
    servers = McpServers({"a": McpServerSpec(url="http://a.example.test/mcp")})
    async with autoconfigure(disable=ONLY_MCP, env={}, mcp_servers=servers) as infra:
        assert infra.mcp_servers is servers and infra.mcp is None
        assert infra.settings.parts["mcp"].source == "引用端物件"


# ── autoconfig 的值檢查 ──────────────────────────────────────────────


def test_missing_reports_legacy_name_and_direct_url() -> None:
    with pytest.raises(InfraConfigError) as e:
        resolve_settings({}, disable=ONLY_MCP)
    assert e.value.missing == ["MCP_URL"]
    with pytest.raises(InfraConfigError) as e:
        resolve_settings({"MCP_SERVERS": "github,drive"}, disable=ONLY_MCP)
    assert e.value.missing == ["MCP_GITHUB_URL", "MCP_DRIVE_URL"]  # 沒有閘道：都要直連位址
    with pytest.raises(InfraConfigError) as e:
        resolve_settings({"MCP_SERVERS": "github", "MCP_GATEWAY_URL": "http://gw.example.test"}, disable=ONLY_MCP)
    assert e.value.missing == ["MCP_GATEWAY_API_KEY"]  # 經閘道：位址可不設，閘道金鑰要


@pytest.mark.parametrize(
    ("servers", "problem"),
    [("GitHub", "小寫"), ("default", "保留"), ("gateway", "保留"), ("gateway_api_key", "保留"), ("a,a", "重複"), ("1x", "小寫")],
)
def test_invalid_server_names(servers: str, problem: str) -> None:
    env = {"MCP_SERVERS": servers, "MCP_GATEWAY_URL": "http://gw.example.test", "MCP_GATEWAY_API_KEY": "k"}
    with pytest.raises(InfraConfigError, match=problem):
        resolve_settings(env, disable=ONLY_MCP)


# ── 唯讀宣告原樣交出 ─────────────────────────────────────────────────


async def test_tool_defs_carry_read_only_hint(direct: StandIn) -> None:
    client = McpProtocolClient(url=f"{direct.url}/mcp")
    defs = {t.name: t for t in await client.list_tool_defs()}
    assert defs["whoami"].annotations == {"readOnlyHint": True}
    assert defs["write"].annotations == {"readOnlyHint": False, "destructiveHint": True}
    assert await client.list_tools() == [t.to_openai() for t in defs.values()]
