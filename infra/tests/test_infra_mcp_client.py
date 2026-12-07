"""`dev.infra.mcp_client`：哪些錯誤會被接住、circuit breaker 的狀態轉移、fallback 注入。"""

from __future__ import annotations

from typing import Any

import aiohttp
import pytest

from dev.infra.mcp_client import CircuitBreaker, CircuitState, FailedCall, McpClient


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Resp:
    def __init__(self, status: int = 200, body: Any = None) -> None:
        self.status = status
        self._body = body if body is not None else {"ok": True}
        self.request_info = None
        self.history = ()

    async def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _client(monkeypatch: pytest.MonkeyPatch, outcome: Any, **kwargs: Any) -> McpClient:
    client = McpClient("http://mcp.example.org/call", **kwargs)

    async def fake_post(name: str, arguments: dict[str, Any]) -> Any:
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(client, "_post", fake_post)
    return client


@pytest.mark.parametrize("exc", [aiohttp.ClientConnectionError("down"), TimeoutError()])
async def test_call_network_failure_returns_false_and_hands_to_fallback(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    seen: list[FailedCall] = []

    async def on_fallback(failed: FailedCall) -> None:
        seen.append(failed)

    client = _client(monkeypatch, exc, on_fallback=on_fallback)
    assert await client.call("tool_x", {"k": 1}) is False
    assert [(f.name, f.arguments) for f in seen] == [("tool_x", {"k": 1})]


async def test_call_programming_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch, KeyError("bug"))
    with pytest.raises(KeyError):
        await client.call("tool_x", {})


async def test_call_success(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _client(monkeypatch, _Resp(200)).call("tool_x", {}) is True


async def test_query_failure_returns_none_and_skips_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[FailedCall] = []

    async def on_fallback(failed: FailedCall) -> None:
        seen.append(failed)

    client = _client(monkeypatch, aiohttp.ClientConnectionError("down"), on_fallback=on_fallback)
    assert await client.query("tool_x", {}) is None
    assert seen == []


async def test_query_non_json_body_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _client(monkeypatch, _Resp(200, ValueError("not json"))).query("q", {}) is None


async def test_query_wraps_non_dict_body(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _client(monkeypatch, _Resp(200, [1, 2])).query("q", {}) == {"result": [1, 2]}


async def test_query_programming_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(KeyError):
        await _client(monkeypatch, KeyError("bug")).query("q", {})


async def test_fallback_failure_is_logged_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(failed: FailedCall) -> None:
        raise RuntimeError("queue unavailable")

    client = _client(monkeypatch, aiohttp.ClientConnectionError("down"), on_fallback=broken)
    assert await client.call("tool_x", {}) is False


async def test_breaker_opens_after_threshold_and_recovers_after_cooldown() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=3, failure_window=60, cooldown=30, clock=clock)
    for _ in range(3):
        assert await breaker.allow()
        await breaker.on_failure()
    assert breaker.state is CircuitState.OPEN
    assert not await breaker.allow()

    clock.now += 30
    assert await breaker.allow()
    assert breaker.state is CircuitState.HALF_OPEN
    await breaker.on_success()
    assert breaker.state is CircuitState.CLOSED


async def test_half_open_failure_reopens() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=1, cooldown=30, clock=clock)
    await breaker.on_failure()
    clock.now += 30
    assert await breaker.allow()
    await breaker.on_failure()
    assert breaker.state is CircuitState.OPEN
    assert not await breaker.allow()


async def test_failures_outside_window_do_not_count() -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=2, failure_window=60, clock=clock)
    await breaker.on_failure()
    clock.now += 61
    await breaker.on_failure()
    assert breaker.state is CircuitState.CLOSED


async def test_open_circuit_skips_request_and_uses_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _Clock()
    breaker = CircuitBreaker(failure_threshold=1, clock=clock)
    await breaker.on_failure()
    seen: list[str] = []

    async def on_fallback(failed: FailedCall) -> None:
        seen.append(failed.reason)

    client = _client(monkeypatch, AssertionError("不該送出請求"), breaker=breaker, on_fallback=on_fallback)
    assert await client.call("tool_x", {}) is False
    assert seen == ["circuit_open"]


def test_empty_endpoint_is_rejected() -> None:
    with pytest.raises(ValueError):
        McpClient("")
