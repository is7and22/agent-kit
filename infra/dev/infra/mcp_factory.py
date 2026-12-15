"""MCP 接線的兩個小工具：閘道改寫與依名稱快取。形狀與 `llm_factory` 相同。

- `via_mcp_gateway()`：有 MCP 閘道時，把伺服器的 spec 改指向閘道上該伺服器的路由。
- `McpServers`：伺服器名 → spec，第一次取用時才建 `McpProtocolClient`、建好後快取。

設定從哪來（環境變數、設定檔）仍是呼叫端的事，本模組不讀任何設定。

    servers = McpServers(
        {
            "github": via_mcp_gateway(McpServerSpec(url=...), gateway=gw, route="github"),
            "drive": McpServerSpec(url=..., headers={"Authorization": "Bearer ..."}),
        },
        identity=lambda: current_identity.get(),   # 呼叫端自己的 ContextVar
    )
    await servers.get("github").call_tool("search", {"q": "..."})

重試、工具授權、稽核在閘道；這裡只有逾時與統一錯誤（`McpCallFailed`）。
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from dev.infra.mcp_protocol import DEFAULT_TIMEOUT_S, IdentitySource, McpProtocolClient, TraceMeta


@dataclass(frozen=True)
class McpServerSpec:
    """一個 MCP 伺服器怎麼連：位址、逾時、憑證等固定 header。"""

    url: str
    timeout: float = DEFAULT_TIMEOUT_S
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)  # 常含憑證，不進 repr

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("McpServerSpec.url 不可為空")
        if self.timeout <= 0:
            raise ValueError(f"timeout 必須為正數（秒），收到 {self.timeout!r}")


@dataclass(frozen=True)
class McpGateway:
    """MCP 閘道。`url` 空字串代表不走閘道；路由是 `{url}/{route}`。"""

    url: str
    api_key: str = field(repr=False)


def via_mcp_gateway(direct: McpServerSpec, *, gateway: McpGateway | None, route: str) -> McpServerSpec:
    """閘道開著就把 spec 改指向閘道上的 `route`，否則原樣回傳 `direct`。

    只換「送去哪裡、帶哪把憑證」：位址換成 `{gateway.url}/{route}`，`Authorization` 換成閘道的
    （直連時的伺服器憑證不送給閘道，由閘道自己持有）；其他 header 與逾時是伺服器的性質，不動。
    """
    if gateway is None or not gateway.url:
        return direct
    route = route.strip("/")
    if not route:
        raise ValueError("走閘道時 route 不可為空")
    if not gateway.api_key:
        raise ValueError("走閘道時 api_key 不可為空")
    return replace(
        direct,
        url=f"{gateway.url.rstrip('/')}/{route}",
        headers={
            **{k: v for k, v in direct.headers.items() if k.lower() != "authorization"},
            "Authorization": f"Bearer {gateway.api_key}",
        },
    )


class McpServers:
    """伺服器名 → `McpProtocolClient`。第一次取用時才建，之後回同一個實例。

    快取的 client 只存 `identity` 這個 callable，不存身分值：每次呼叫才取這一輪的身分，
    並行的兩輪共用同一個 client 也各帶各的。快取是這個物件自己的，不是模組級全域。
    """

    def __init__(
        self,
        specs: Mapping[str, McpServerSpec],
        *,
        identity: IdentitySource | None = None,
        trace_meta: TraceMeta | None = None,
    ) -> None:
        if not specs:
            raise ValueError("McpServers 至少要一個伺服器")
        self._specs = dict(specs)
        self._identity = identity
        self._trace_meta = trace_meta
        self._built: dict[str, McpProtocolClient] = {}
        self._lock = threading.Lock()

    def names(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def __contains__(self, name: object) -> bool:
        return name in self._specs

    def spec(self, name: str) -> McpServerSpec:
        try:
            return self._specs[name]
        except KeyError as e:
            raise KeyError(f"沒有這個 MCP 伺服器：{name!r}（已定義：{sorted(self._specs)}）") from e

    def get(self, name: str) -> McpProtocolClient:
        spec = self.spec(name)
        with self._lock:
            client = self._built.get(name)
            if client is None:
                client = McpProtocolClient(
                    url=spec.url,
                    timeout=spec.timeout,
                    headers=dict(spec.headers),
                    trace_meta=self._trace_meta,
                    identity=self._identity,
                )
                self._built[name] = client
            return client
