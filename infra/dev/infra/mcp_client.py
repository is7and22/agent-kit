"""MCP HTTP 客戶端，帶 circuit breaker。

端點位址、逾時、門檻都由呼叫端給，本模組不讀設定、不寫資料庫。

Circuit breaker 狀態機（預設值）：

    CLOSED    → OPEN:      60 秒內累積 3 次失敗
    OPEN      → HALF_OPEN: 冷卻 30 秒後允許一次試探
    HALF_OPEN → CLOSED:    試探成功
    HALF_OPEN → OPEN:      試探失敗，重新計時

`call()` 失敗或被 circuit 擋下時，若有注入 `on_fallback`，把那次呼叫交給它
（例如寫進待重送佇列）；要不要補送、存在哪裡是呼叫端的事。

    client = McpClient(endpoint_url=f"{settings.mcp_base_url}/call")
    ok = await client.call("tool_name", {"key": "value"})
    ...
    await client.close()
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import aiohttp
from loguru import logger


class CircuitState(Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """滑動視窗計失敗次數的 circuit breaker。`clock` 可注入，測試不必等真實時間。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        failure_window: float = 60.0,
        cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold 至少為 1")
        if failure_window <= 0 or cooldown <= 0:
            raise ValueError("failure_window 與 cooldown 必須為正數（秒）")
        self._threshold = failure_threshold
        self._window = failure_window
        self._cooldown = cooldown
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._failures: list[float] = []
        self._opened_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        return self._state

    async def allow(self) -> bool:
        async with self._lock:
            if self._state is CircuitState.CLOSED:
                return True
            if self._state is CircuitState.OPEN:
                if self._clock() - self._opened_at >= self._cooldown:
                    self._state = CircuitState.HALF_OPEN
                    logger.info("[McpClient] circuit HALF_OPEN — testing")
                    return True
                return False
            return True  # HALF_OPEN：允許試探

    async def on_success(self) -> None:
        async with self._lock:
            if self._state is not CircuitState.CLOSED:
                logger.info("[McpClient] circuit CLOSED — server recovered")
            self._state = CircuitState.CLOSED
            self._failures.clear()

    async def on_failure(self) -> None:
        async with self._lock:
            now = self._clock()
            self._failures.append(now)
            cutoff = now - self._window
            self._failures = [t for t in self._failures if t > cutoff]
            if self._state is CircuitState.HALF_OPEN or len(self._failures) >= self._threshold:
                self._state = CircuitState.OPEN
                self._opened_at = now
                logger.warning(
                    "[McpClient] circuit OPEN | failures={} in last {:.0f}s",
                    len(self._failures),
                    self._window,
                )


@dataclass(frozen=True)
class FailedCall:
    """`call()` 沒送成功的那一次，交給 `on_fallback`。"""

    name: str
    arguments: dict[str, Any]
    reason: str  # "circuit_open" 或例外的字串


FallbackHandler = Callable[[FailedCall], Awaitable[None]]


class McpClient:
    """對一個 MCP HTTP 端點送 `{"name", "arguments"}`。

    - `endpoint_url`：完整的呼叫位址。
    - `on_fallback`：`call()` 失敗或被 circuit 擋下時呼叫；它自己失敗只記 log，
      呼叫端已經拿到 `False`。
    - `breaker`：不給就用預設門檻建一個。每個 client 一個，不共用模組級狀態。

    連線池在第一次呼叫時建立；行程結束前呼叫 `close()`。
    """

    def __init__(
        self,
        endpoint_url: str,
        *,
        connect_timeout: float = 3.0,
        read_timeout: float = 10.0,
        connection_limit: int = 20,
        breaker: CircuitBreaker | None = None,
        on_fallback: FallbackHandler | None = None,
    ) -> None:
        if not endpoint_url:
            raise ValueError("endpoint_url 不可為空")
        self._url = endpoint_url
        self._timeout = aiohttp.ClientTimeout(connect=connect_timeout, sock_read=read_timeout)
        self._limit = connection_limit
        self._breaker = breaker or CircuitBreaker()
        self._on_fallback = on_fallback
        self._session: aiohttp.ClientSession | None = None

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(limit=self._limit, ttl_dns_cache=300)
            self._session = aiohttp.ClientSession(timeout=self._timeout, connector=connector)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _post(self, name: str, arguments: dict[str, Any]) -> aiohttp.ClientResponse:
        resp = await self._get_session().post(self._url, json={"name": name, "arguments": arguments})
        if resp.status >= 500:
            raise aiohttp.ClientResponseError(resp.request_info, resp.history, status=resp.status)
        return resp

    async def call(self, name: str, arguments: dict[str, Any]) -> bool:
        """送出一次呼叫。成功回 `True`；失敗或被 circuit 擋下回 `False`，不丟例外。

        只接連線、逾時、5xx；其他例外是程式問題，往上丟。
        """
        if not await self._breaker.allow():
            logger.warning("[McpClient] circuit OPEN — skip | name={}", name)
            await self._fallback(FailedCall(name=name, arguments=arguments, reason="circuit_open"))
            return False
        try:
            resp = await self._post(name, arguments)
        except (TimeoutError, aiohttp.ClientError) as e:
            await self._breaker.on_failure()
            logger.error("[McpClient] failed | name={} | error={}", name, e)
            await self._fallback(FailedCall(name=name, arguments=arguments, reason=str(e)))
            return False
        await self._breaker.on_success()
        logger.info("[McpClient] ok | name={} | status={}", name, resp.status)
        return True

    async def query(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        """送出查詢並回傳回應 body。circuit OPEN 或請求失敗回 `None`，不走 fallback。

        回應不是 JSON 物件時包成 `{"result": body}`。
        """
        if not await self._breaker.allow():
            logger.warning("[McpClient] circuit OPEN — query skip | name={}", name)
            return None
        try:
            resp = await self._post(name, arguments)
            body = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError) as e:  # ValueError：回應不是 JSON
            await self._breaker.on_failure()
            logger.error("[McpClient] query failed | name={} | error={}", name, e)
            return None
        await self._breaker.on_success()
        logger.info("[McpClient] query ok | name={} | status={}", name, resp.status)
        return body if isinstance(body, dict) else {"result": body}

    async def _fallback(self, failed: FailedCall) -> None:
        if self._on_fallback is None:
            return
        try:
            await self._on_fallback(failed)
        except Exception:  # noqa: BLE001 — fallback 是呼叫端的程式，它失敗不該讓 call() 丟例外；記 log
            logger.exception("[McpClient] on_fallback failed | name={}", failed.name)
