"""OpenObserve 的 search API：`POST /api/<org>/_search?type=traces`，body 帶 SQL 與時間窗（微秒）。

只讀。查詢函式吃 `SearchApi`，測試注入替身，不連網路。
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

from dev.trace.spans import Span, parse_span

_TRACE_ID = re.compile(r"^[0-9a-fA-F]{16,32}$")
_STREAM = re.compile(r"^[A-Za-z0-9_.-]+$")
#: 一個 trace 最多撈幾個 span；超過就停，免得打錯條件把整個 stream 撈回來
MAX_SPANS = 20_000
PAGE_SIZE = 1_000
LATEST_CANDIDATES = 500


class SearchError(RuntimeError):
    """API 回錯誤，或回傳的形狀不對。"""


class SearchApi(Protocol):
    def search(self, sql: str, *, start_us: int, end_us: int, offset: int, size: int) -> list[dict[str, Any]]: ...


def basic_auth(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode("ascii")


Opener = Callable[[urllib.request.Request, float], Any]


def _urlopen(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - 位址由呼叫端給，只送 http(s)


class OpenObserve:
    """`authorization` 是完整的 Authorization 標頭值（`Basic …`）。"""

    def __init__(self, base_url: str, org: str, authorization: str, *, timeout: float = 30.0,
                 opener: Opener = _urlopen) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError(f"OpenObserve 位址要以 http:// 或 https:// 開頭：{base_url!r}")
        self.endpoint = f"{base_url.rstrip('/')}/api/{org}/_search?type=traces"
        self.authorization = authorization
        self.timeout = timeout
        self.opener = opener

    def search(self, sql: str, *, start_us: int, end_us: int, offset: int, size: int) -> list[dict[str, Any]]:
        body = {"query": {"sql": sql, "start_time": start_us, "end_time": end_us, "from": offset, "size": size}}
        request = urllib.request.Request(
            self.endpoint, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": self.authorization},
        )
        try:
            with self.opener(request, self.timeout) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise SearchError(f"OpenObserve 回 HTTP {exc.code}：{detail}") from exc
        except urllib.error.URLError as exc:
            raise SearchError(f"連不到 OpenObserve：{exc.reason}") from exc
        hits = payload.get("hits") if isinstance(payload, dict) else None
        if not isinstance(hits, list):
            raise SearchError(f"OpenObserve 回傳沒有 hits：{str(payload)[:300]}")
        return hits


def _stream(name: str) -> str:
    if not _STREAM.match(name):
        raise ValueError(f"stream 名稱只能有英數、底線、點、連字號：{name!r}")
    return f'"{name}"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def fetch_trace(api: SearchApi, *, stream: str, trace_id: str, start_us: int, end_us: int) -> list[Span]:
    """同一個 trace id 的全部 span（不只 invoke_agent 子樹）。分頁撈到底，超過 `MAX_SPANS` 就停。"""
    if not _TRACE_ID.match(trace_id):
        raise ValueError(f"trace id 應該是 16 到 32 位十六進位：{trace_id!r}")
    sql = (f"SELECT * FROM {_stream(stream)} WHERE trace_id = {_literal(trace_id.lower())} "
           "ORDER BY start_time, span_id")
    rows: list[dict[str, Any]] = []
    while len(rows) < MAX_SPANS:
        page = api.search(sql, start_us=start_us, end_us=end_us, offset=len(rows), size=PAGE_SIZE)
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            break
    return [parse_span(r) for r in rows]


def latest_trace_id(api: SearchApi, *, stream: str, service: str | None, start_us: int, end_us: int) -> str | None:
    """時間窗內最新一次提問的 trace id；沒有就 None。

    子圖也產 invoke_agent span，而且開始得比根晚，所以不能直接取開始時間最大的那個：
    先依 trace 分組取最早的 invoke_agent（就是根），再取根最新的那個 trace。
    """
    where = "operation_name LIKE 'invoke_agent%'"
    if service:
        where += f" AND service_name = {_literal(service)}"
    sql = f"SELECT trace_id, start_time FROM {_stream(stream)} WHERE {where} ORDER BY start_time DESC"
    rows = api.search(sql, start_us=start_us, end_us=end_us, offset=0, size=LATEST_CANDIDATES)
    roots: dict[str, int] = {}
    for row in rows:
        trace_id, start = row.get("trace_id"), row.get("start_time")
        if not trace_id or start is None:
            continue
        start_ns = int(start)
        roots[str(trace_id)] = min(start_ns, roots.get(str(trace_id), start_ns))
    if not roots:
        return None
    return max(roots.items(), key=lambda item: (item[1], item[0]))[0]
