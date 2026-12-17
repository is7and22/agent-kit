"""OpenObserve 回傳的 span 列 → `Span`。

OpenObserve 把 OTel 屬性攤平成欄位，`.` 換成 `_`（`gen_ai.usage.input_tokens` →
`gen_ai_usage_input_tokens`）。時間單位不一致，換錯不會報錯，只會得到差一千倍的數字：

| 欄位 | 單位 |
|---|---|
| `start_time`、`end_time` | 奈秒 |
| `duration` | 微秒 |
| `_timestamp`、search API 的 `start_time` / `end_time` 參數、畫面網址的 `from` / `to` | 微秒 |

數字欄位有時是字串（例：`http_status_code` 是 `"401"`），一律在這裡轉型。
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    start_ns: int
    end_ns: int
    duration_us: int
    service: str
    operation: str
    kind: str
    status: str
    status_message: str | None
    exception_messages: tuple[str, ...]
    gen_ai_operation: str | None
    agent_name: str | None
    task_name: str | None
    tool_name: str | None
    mcp_method: str | None
    request_model: str | None
    response_model: str | None
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    http_status: str | None
    # kit 的 `NodeObserver` 經項目 sink 寫的欄位（`dev.chat.span_fields`）；沒接就是 None
    correlation_id: str | None = None
    queue_ms: int | None = None
    outcome: str | None = None
    error_type: str | None = None
    retries: int | None = None
    time_to_first_token_ms: int | None = None

    @property
    def is_error(self) -> bool:
        return self.status.upper() == "ERROR"

    @property
    def is_server(self) -> bool:
        """OTel 的 SpanKind：1 INTERNAL、2 SERVER、3 CLIENT；OpenObserve 存數字字串，也接受名稱。"""
        return self.kind in ("2", "SERVER", "SPAN_KIND_SERVER")


def _text(row: Mapping[str, object], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int(row: Mapping[str, object], key: str) -> int | None:
    value = row.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{key} 不是數字：{value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return int(str(value).strip())


def _required(row: Mapping[str, object], key: str) -> str:
    value = _text(row, key)
    if value is None:
        raise ValueError(f"span 缺欄位 {key}：{dict(row)!r}")
    return value


def _exceptions(raw: object) -> tuple[str, ...]:
    """`events` 欄位是 JSON 字串；只取 exception 事件的型別與訊息，不取 stacktrace。"""
    if not raw:
        return ()
    events = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(events, list):
        return ()
    out: list[str] = []
    for event in events:
        if not isinstance(event, Mapping) or event.get("name") != "exception":
            continue
        kind = str(event.get("exception.type") or "").strip()
        message = str(event.get("exception.message") or "").strip()
        text = f"{kind}: {message}" if kind and message else kind or message
        if text:
            out.append(text)
    return tuple(out)


def parse_span(row: Mapping[str, object]) -> Span:
    start_ns = _int(row, "start_time")
    if start_ns is None:
        raise ValueError(f"span 缺欄位 start_time：{dict(row)!r}")
    end_ns = _int(row, "end_time")
    duration_us = _int(row, "duration")
    if duration_us is None:
        duration_us = (end_ns - start_ns) // 1000 if end_ns is not None else 0
    if end_ns is None:
        end_ns = start_ns + duration_us * 1000
    return Span(
        trace_id=_required(row, "trace_id"),
        span_id=_required(row, "span_id"),
        parent_id=_text(row, "reference_parent_span_id"),
        start_ns=start_ns,
        end_ns=end_ns,
        duration_us=duration_us,
        service=_text(row, "service_name") or "?",
        operation=_text(row, "operation_name") or "?",
        kind=(_text(row, "span_kind") or "").upper(),
        status=_text(row, "span_status") or "UNSET",
        status_message=_text(row, "status_message"),
        exception_messages=_exceptions(row.get("events")),
        gen_ai_operation=_text(row, "gen_ai_operation_name"),
        agent_name=_text(row, "gen_ai_agent_name"),
        task_name=_text(row, "gen_ai_task_name"),
        tool_name=_text(row, "gen_ai_tool_name"),
        mcp_method=_text(row, "mcp_method_name"),
        request_model=_text(row, "gen_ai_request_model"),
        response_model=_text(row, "gen_ai_response_model"),
        input_tokens=_int(row, "gen_ai_usage_input_tokens"),
        output_tokens=_int(row, "gen_ai_usage_output_tokens"),
        total_tokens=_int(row, "gen_ai_usage_total_tokens"),
        http_status=_text(row, "http_status_code") or _text(row, "http_response_status_code"),
        correlation_id=_text(row, "kit_correlation_id"),
        queue_ms=_int(row, "kit_queue_duration_ms"),
        outcome=_text(row, "kit_node_outcome"),
        error_type=_text(row, "error_type"),
        retries=_int(row, "kit_node_retries"),
        time_to_first_token_ms=_int(row, "kit_llm_time_to_first_token_ms"),
    )
