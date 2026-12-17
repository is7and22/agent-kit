"""一個 trace 的全部 span → 摘要（純資料，文字與 `--json` 共用）。

讀的是自動埋點產的 span，各 LangGraph agent 都一樣：

| span | 怎麼認 |
|---|---|
| 一次提問的根 | `gen_ai_operation_name = invoke_agent`，且祖先裡沒有另一個 invoke_agent（子圖也會產 invoke_agent） |
| 節點 | `gen_ai_operation_name = task`（`execute_task <節點>`）；名稱等於 agent 名稱的是子圖外殼，略過。LangChain middleware 的節點（`<名字>.before_model` 這類）多帶 `"layer": "technical"` |
| 路由函式 | 父 span 也是節點的 task（條件邊在節點寫完之後跑，掛在該節點底下） |
| 模型呼叫 | `gen_ai_operation_name` 是 chat 一類、不是 SERVER 的 span，且祖先裡沒有另一個模型呼叫 |
| 模型閘道 | `gen_ai_operation_name` 是 chat 一類的 SERVER span；它掛在 HTTP client span 底下，跟模型呼叫是兄弟不是子孫，依時間配給同一個節點裡包住它的那次呼叫；配不到就自己算一次呼叫 |
| 工具呼叫 | `mcp_method_name = tools/call` 或 `gen_ai_operation_name = execute_tool`，取最外層那個 |
| 其他 MCP 請求 | 有 `mcp_method_name` 而不是 tools/call 的最外層 span（server/discover、tools/list…） |
| 錯誤 | `span_status = ERROR` |

kit 的 `NodeObserver` 寫的欄位（`kit_node_outcome`、`kit_queue_duration_ms`…）有才帶：節點多帶
`outcome`、`queue_ms`、`error_type`、`retries`，模型呼叫多帶 `ttft_ms`，子樹裡有關聯編號時帶 `correlation_id`。
沒接的項目輸出跟以前一樣。

一律用同一個 trace id 撈到的全部 span 算，不只走 invoke_agent 子樹：graph 之前連 MCP、
HTTP 入口這些 span 不在子樹裡，只走子樹會少算。不在子樹的另列一段，模型、工具、錯誤也標出來。

排序一律依開始時間（同時開始再依 span id），不依 API 回傳順序：同一筆查兩次輸出要一樣。
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from dev.trace.labels import NodeLabels
from dev.trace.spans import Span

MODEL_OPERATIONS = frozenset({"chat", "text_completion", "generate_content"})
_DEFAULT_AGENT_NAMES = frozenset({"LangGraph"})
_TOOL_IN_OPERATION = re.compile(r"tools/call\s+(\S+)\s*$")
_MCP_IN_OPERATION = re.compile(r"^MCP send (\S+)")
#: LangChain middleware 的節點名（與 `dev.manifest.framework` 同一條規則；本套件不 import 它）
_MIDDLEWARE_NODE = re.compile(r"^.+\.(before_agent|before_model|after_model|after_agent)$")
#: 畫面網址的時間窗前後各放寬多少（微秒）：span 的時間與畫面的查詢窗都是近似值
_URL_PADDING_US = 60_000_000


class NoAgentRoot(LookupError):
    """trace 裡沒有 invoke_agent span：不是一次提問，或 trace id 打錯。"""


@dataclass(frozen=True)
class Links:
    """產生網址要的設定；沒給的那個網址就不印。"""

    openobserve_url: str | None = None
    org: str | None = None
    stream: str = "default"
    langfuse_host: str | None = None
    langfuse_project_id: str | None = None


def _ns_to_iso(ns: int) -> str:
    return datetime.fromtimestamp(ns // 1000 / 1_000_000, tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Tree:
    def __init__(self, spans: Iterable[Span]) -> None:
        ordered = sorted(spans, key=lambda s: (s.start_ns, s.span_id))
        seen: dict[str, Span] = {}
        for span in ordered:  # OpenObserve 偶爾回重複的列；同一個 span id 只留一筆
            seen.setdefault(span.span_id, span)
        self.spans = list(seen.values())
        self.by_id = seen

    def ancestors(self, span: Span) -> list[Span]:
        """由近到遠。父 span 不在這批資料裡就停。"""
        out: list[Span] = []
        visited = {span.span_id}
        parent = span.parent_id
        while parent and parent in self.by_id and parent not in visited:
            visited.add(parent)
            node = self.by_id[parent]
            out.append(node)
            parent = node.parent_id
        return out


def _is_root(span: Span) -> bool:
    return span.gen_ai_operation == "invoke_agent" or span.operation.startswith("invoke_agent")


def _is_task(span: Span) -> bool:
    return span.gen_ai_operation == "task" or span.operation.startswith("execute_task ")


def _task_name(span: Span) -> str:
    return span.task_name or span.operation.removeprefix("execute_task ").strip()


def _is_model(span: Span) -> bool:
    return span.gen_ai_operation in MODEL_OPERATIONS


def _is_tool(span: Span) -> bool:
    return span.mcp_method == "tools/call" or span.gen_ai_operation == "execute_tool"


def _mcp_method(span: Span) -> str | None:
    if span.mcp_method:
        return span.mcp_method
    match = _MCP_IN_OPERATION.match(span.operation)
    return match.group(1) if match else None


def _error_message(span: Span) -> str:
    parts: list[str] = []
    if span.status_message:
        parts.append(span.status_message)
    parts.extend(m for m in span.exception_messages if m not in parts)
    if span.http_status and span.http_status.isdigit() and int(span.http_status) >= 400:
        parts.append(f"HTTP {span.http_status}")
    return "；".join(parts) if parts else "（沒有訊息）"


def _observed(span: Span) -> dict[str, Any]:
    """kit 經 sink 寫上節點 span 的欄位，有才帶。"""
    fields = {"outcome": span.outcome, "queue_ms": span.queue_ms,
              "error_type": span.error_type if span.outcome == "error" else None, "retries": span.retries}
    return {k: v for k, v in fields.items() if v is not None}


def _sum(values: Iterable[int | None]) -> int:
    return sum(v for v in values if v is not None)


class _Summarizer:
    def __init__(self, spans: Iterable[Span], labels: NodeLabels | None) -> None:
        self.tree = _Tree(spans)
        self.labels = labels or NodeLabels()
        self.roots = [s for s in self.tree.spans
                      if _is_root(s) and not any(_is_root(a) for a in self.tree.ancestors(s))]
        if not self.roots:
            trace_ids = sorted({s.trace_id for s in self.tree.spans})
            raise NoAgentRoot(f"trace {', '.join(trace_ids) or '（沒有 span）'} 裡沒有 invoke_agent span")
        self.origin = self.roots[0].start_ns
        root_ids = {r.span_id for r in self.roots}
        self.subtree = {s.span_id for s in self.tree.spans
                        if s.span_id in root_ids or any(a.span_id in root_ids for a in self.tree.ancestors(s))}
        self.agent_names = {s.agent_name for s in self.tree.spans if _is_root(s) and s.agent_name} or set(_DEFAULT_AGENT_NAMES)
        self._paths: dict[str, tuple[str, ...]] = {}

    # ---- 節點 ----------------------------------------------------------------
    def _is_wrapper(self, span: Span) -> bool:
        return _is_task(span) and _task_name(span) in self.agent_names

    def _is_route(self, span: Span) -> bool:
        parent = self.tree.by_id.get(span.parent_id or "")
        return parent is not None and _is_task(parent) and not self._is_wrapper(parent)

    def _is_node(self, span: Span) -> bool:
        return _is_task(span) and not self._is_wrapper(span) and not self._is_route(span)

    def _path(self, span: Span) -> tuple[str, ...]:
        """節點 id 的各段：外層節點由遠到近，再接自己。子圖裡的節點是 `flow:node`，同 graphdoc。"""
        if span.span_id not in self._paths:
            outer = [_task_name(a) for a in reversed(self.tree.ancestors(span)) if self._is_node(a)]
            self._paths[span.span_id] = (*outer, _task_name(span))
        return self._paths[span.span_id]

    def _node_of(self, span: Span) -> str | None:
        """span 屬於哪個節點：最近的節點祖先的 id。"""
        for a in self.tree.ancestors(span):
            if self._is_node(a):
                return ":".join(self._path(a))
        return None

    def _node_display(self, node_id: str | None) -> str | None:
        if node_id is None:
            return None
        return self.labels.nodes.get(node_id, node_id)

    def _offset(self, span: Span) -> int:
        return (span.start_ns - self.origin) // 1000

    def nodes(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for span in self.tree.spans:
            if span.span_id not in self.subtree or not _is_task(span) or self._is_wrapper(span):
                continue
            if self._is_route(span):
                parent = self.tree.by_id[span.parent_id or ""]
                name = _task_name(span)
                out.append({"kind": "route", "id": name, "label": self.labels.routes.get(name),
                            "depth": len(self._path(parent)), "offset_us": self._offset(span),
                            "duration_us": span.duration_us, "error": span.is_error})
            else:
                node_id = ":".join(self._path(span))
                entry = {"kind": "node", "id": node_id, "label": self.labels.nodes.get(node_id),
                         "depth": len(self._path(span)) - 1, "offset_us": self._offset(span),
                         "duration_us": span.duration_us, "error": span.is_error}
                if _MIDDLEWARE_NODE.match(_task_name(span)):
                    entry["layer"] = "technical"
                entry.update(_observed(span))
                out.append(entry)
        return out

    # ---- 模型、工具、MCP ------------------------------------------------------
    def _descendants(self, span: Span) -> list[Span]:
        return [s for s in self.tree.spans if any(a.span_id == span.span_id for a in self.tree.ancestors(s))]

    def _gateways(self) -> dict[str, Span]:
        """模型呼叫的 span id → 配到的閘道 span。閘道開始時間落在呼叫期間、屬於同一個節點；
        有多次呼叫包住它時取開始最晚的那次（最內層）。"""
        calls = [s for s in self.tree.spans if _is_model(s) and not s.is_server]
        matched: dict[str, Span] = {}
        for gateway in (s for s in self.tree.spans if _is_model(s) and s.is_server):
            node = self._node_of(gateway)
            candidates = [c for c in calls if c.span_id not in matched and c.start_ns <= gateway.start_ns <= c.end_ns
                          and self._node_of(c) == node]
            if candidates:
                matched[candidates[-1].span_id] = gateway
        return matched

    def model_calls(self) -> list[dict[str, Any]]:
        gateways = self._gateways()
        paired = {g.span_id for g in gateways.values()}
        out: list[dict[str, Any]] = []
        for span in self.tree.spans:
            if not _is_model(span) or span.span_id in paired or any(_is_model(a) for a in self.tree.ancestors(span)):
                continue
            gateway = gateways.get(span.span_id)
            source = span if span.input_tokens is not None or gateway is None else gateway
            total = source.total_tokens
            if total is None and (source.input_tokens is not None or source.output_tokens is not None):
                total = _sum((source.input_tokens, source.output_tokens))
            node = self._node_of(span)
            out.append({
                "node": node, "node_display": self._node_display(node),
                "model": span.response_model or (gateway.response_model or gateway.request_model if gateway else None)
                         or span.request_model,
                "input_tokens": source.input_tokens, "output_tokens": source.output_tokens, "total_tokens": total,
                "duration_us": span.duration_us,
                "gateway_duration_us": gateway.duration_us if gateway else None,
                "offset_us": self._offset(span), "in_subtree": span.span_id in self.subtree,
                "error": span.is_error or (gateway is not None and gateway.is_error),
            })
            if span.time_to_first_token_ms is not None:
                out[-1]["ttft_ms"] = span.time_to_first_token_ms
        return out

    def tool_calls(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for span in self.tree.spans:
            if not _is_tool(span) or any(_is_tool(a) for a in self.tree.ancestors(span)):
                continue
            name = span.tool_name or next((d.tool_name for d in self._descendants(span) if d.tool_name), None)
            if name is None:
                match = _TOOL_IN_OPERATION.search(span.operation)
                name = match.group(1) if match else span.operation
            node = self._node_of(span)
            entry = {"name": name, "node": node, "node_display": self._node_display(node),
                     "duration_us": span.duration_us, "offset_us": self._offset(span),
                     "in_subtree": span.span_id in self.subtree, "error": span.is_error}
            if name in self.labels.tools:
                entry["label"] = self.labels.tools[name]
            out.append(entry)
        return out

    def mcp_requests(self) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for span in self.tree.spans:
            method = _mcp_method(span)
            if method is None or method == "tools/call":
                continue
            if any(_mcp_method(a) for a in self.tree.ancestors(span)):
                continue
            group = groups.setdefault(method, {"method": method, "count": 0, "duration_us": 0, "outside_subtree": 0})
            group["count"] += 1
            group["duration_us"] += span.duration_us
            group["outside_subtree"] += span.span_id not in self.subtree
        return [groups[k] for k in sorted(groups)]

    # ---- 錯誤與子樹外 ---------------------------------------------------------
    def errors(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for span in self.tree.spans:
            if not span.is_error:
                continue
            node = self._node_of(span)
            out.append({"service": span.service, "operation": span.operation, "node": node,
                        "node_display": self._node_display(node), "message": _error_message(span),
                        "offset_us": self._offset(span), "in_subtree": span.span_id in self.subtree})
        return out

    def outside(self) -> dict[str, Any]:
        groups: dict[tuple[str, str], dict[str, Any]] = {}
        for span in self.tree.spans:
            if span.span_id in self.subtree:
                continue
            group = groups.setdefault((span.service, span.operation),
                                      {"service": span.service, "operation": span.operation, "count": 0, "duration_us": 0})
            group["count"] += 1
            group["duration_us"] += span.duration_us
        return {"count": _sum(g["count"] for g in groups.values()), "groups": list(groups.values())}

    # ---- 網址 ----------------------------------------------------------------
    def urls(self, links: Links) -> dict[str, str | None]:
        trace_id = self.roots[0].trace_id
        first_us = min(s.start_ns for s in self.tree.spans) // 1000
        last_us = max(s.end_ns for s in self.tree.spans) // 1000
        openobserve = None
        if links.openobserve_url and links.org:
            query = urlencode({"stream": links.stream, "trace_id": trace_id,
                               "from": first_us - _URL_PADDING_US, "to": last_us + _URL_PADDING_US,
                               "org_identifier": links.org})
            openobserve = f"{links.openobserve_url.rstrip('/')}/web/traces/trace-details?{query}"
        langfuse = None
        if links.langfuse_project_id:
            host = (links.langfuse_host or "https://cloud.langfuse.com").rstrip("/")
            stamp = quote(_ns_to_iso(self.origin), safe="")
            langfuse = f"{host}/project/{quote(links.langfuse_project_id, safe='')}/traces/{trace_id}?timestamp={stamp}"
        return {"openobserve": openobserve, "langfuse": langfuse}


def summarize(spans: Iterable[Span], *, labels: NodeLabels | None = None, links: Links | None = None) -> dict[str, Any]:
    """全部 span → 摘要。沒有 invoke_agent 根就 raise `NoAgentRoot`，不產空摘要。"""
    s = _Summarizer(spans, labels)
    calls = s.model_calls()
    tools = s.tool_calls()
    first = min(x.start_ns for x in s.tree.spans)
    last = max(x.end_ns for x in s.tree.spans)
    summary: dict[str, Any] = {
        "trace_id": s.roots[0].trace_id,
        "start_ns": s.origin,
        "start_utc": _ns_to_iso(s.origin),
        "agent_duration_us": (max(r.end_ns for r in s.roots) - s.origin) // 1000,
        "trace_duration_us": (last - first) // 1000,
        "span_count": len(s.tree.spans),
        "roots": [{"span_id": r.span_id, "service": r.service, "offset_us": s._offset(r), "duration_us": r.duration_us}
                  for r in s.roots],
        "nodes": s.nodes(),
        "model_calls": calls,
        "model_totals": {
            "count": len(calls),
            "input_tokens": _sum(c["input_tokens"] for c in calls),
            "output_tokens": _sum(c["output_tokens"] for c in calls),
            "total_tokens": _sum(c["total_tokens"] for c in calls),
            "duration_us": _sum(c["duration_us"] for c in calls),
        },
        "tool_calls": tools,
        "tool_totals": {"count": len(tools), "duration_us": _sum(t["duration_us"] for t in tools)},
        "mcp_requests": s.mcp_requests(),
        "errors": s.errors(),
        "outside_subtree": s.outside(),
        "urls": s.urls(links or Links()),
    }
    # kit 的根屬性寫在 root chain run 的 span（`LangGraph.workflow`），不在 invoke_agent 上：取子樹裡第一個有的
    correlation = next((x.correlation_id for x in s.tree.spans if x.span_id in s.subtree and x.correlation_id), None)
    if correlation is not None:
        summary["correlation_id"] = correlation
    return summary
