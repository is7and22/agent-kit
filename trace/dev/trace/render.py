"""摘要 → 給人讀的文字。欄位順序固定，golden file 逐字比對。

順序：時間、trace id、總耗時；節點；模型呼叫；工具呼叫；其他 MCP 請求；錯誤；
不在 invoke_agent 子樹的 span；網址。耗時一律毫秒、一位小數。
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, tzinfo
from typing import Any

_OUTSIDE = "（子樹外）"


def _ms(us: int | None) -> str:
    return "—" if us is None else f"{us / 1000:.1f} ms"


def _offset(us: int) -> str:
    return f"+{us / 1000:.1f} ms"


def _num(value: int | None) -> str:
    return "—" if value is None else str(value)


def _where(item: Mapping[str, Any]) -> str:
    parts = []
    if item.get("node_display"):
        parts.append(f"於 {item['node_display']}")
    if not item["in_subtree"]:
        parts.append(_OUTSIDE)
    return f"  {' '.join(parts)}" if parts else ""


def _tokens(item: Mapping[str, Any]) -> str:
    return (f"輸入 {_num(item['input_tokens'])} / 輸出 {_num(item['output_tokens'])}"
            f" / 合計 {_num(item['total_tokens'])} tokens")


def _observed(node: Mapping[str, Any]) -> str:
    """接了 kit `NodeObserver` 的節點：排隊、執行兩段與結果。沒有排入時間的排隊印「—」。"""
    queue = "—" if node.get("queue_ms") is None else f"{node['queue_ms']:.1f} ms"
    result = node["outcome"]
    if node.get("error_type"):
        result += f" {node['error_type']}"
    if node.get("retries"):
        result += f"，重試 {node['retries']} 次"
    return f"排隊 {queue} / 執行 {_ms(node['duration_us'])}  {result}"


def render_text(summary: Mapping[str, Any], *, tz: tzinfo) -> str:
    lines: list[str] = []
    start = datetime.fromtimestamp(summary["start_ns"] // 1000 / 1_000_000, tz=tz)
    roots = summary["roots"]
    lines.append(f"時間      {start.isoformat(sep=' ', timespec='milliseconds')}")
    lines.append(f"trace id  {summary['trace_id']}")
    if summary.get("correlation_id"):
        lines.append(f"關聯編號  {summary['correlation_id']}")
    lines.append(f"總耗時    {_ms(summary['agent_duration_us'])}（invoke_agent 根 {len(roots)} 個）；"
                 f"整條 trace {_ms(summary['trace_duration_us'])}、{summary['span_count']} 個 span")

    nodes = summary["nodes"]
    lines.append("")
    lines.append(f"節點（依開始時間）：{sum(n['kind'] == 'node' for n in nodes)} 個")
    for n in nodes:
        name = n["label"] or n["id"]
        indent = "  " * n["depth"]
        mark = "↳ " if n["kind"] == "route" else ""
        error = "  錯誤" if n["error"] else ""
        if "outcome" in n:
            lines.append(f"  {_offset(n['offset_us']):>11}  {indent}{mark}{name}  {_observed(n)}")
        else:
            lines.append(f"  {_offset(n['offset_us']):>11}  {indent}{mark}{name}  {_ms(n['duration_us'])}{error}")

    calls = summary["model_calls"]
    totals = summary["model_totals"]
    lines.append("")
    lines.append(f"模型呼叫：{totals['count']} 次")
    for i, c in enumerate(calls, 1):
        gateway = f"（閘道 {_ms(c['gateway_duration_us'])}）" if c["gateway_duration_us"] is not None else ""
        error = "  錯誤" if c["error"] else ""
        first = f"（首字 {c['ttft_ms']:.1f} ms）" if "ttft_ms" in c else ""
        lines.append(f"  {i}. {c['model'] or '?'}  {_tokens(c)}  {_ms(c['duration_us'])}{first}{gateway}{_where(c)}{error}")
    if calls:
        lines.append(f"  合計  {_tokens(totals)}  {_ms(totals['duration_us'])}")

    tools = summary["tool_calls"]
    lines.append("")
    lines.append(f"工具呼叫：{summary['tool_totals']['count']} 次")
    for i, t in enumerate(tools, 1):
        error = "  錯誤" if t["error"] else ""
        lines.append(f"  {i}. {t['name']}  {_ms(t['duration_us'])}{_where(t)}{error}")
    if tools:
        lines.append(f"  合計  {_ms(summary['tool_totals']['duration_us'])}")

    mcp = summary["mcp_requests"]
    lines.append("")
    lines.append("其他 MCP 請求：" + ("無" if not mcp else f"{sum(m['count'] for m in mcp)} 次"))
    for m in mcp:
        outside = f"，{m['outside_subtree']} 次{_OUTSIDE}" if m["outside_subtree"] else ""
        lines.append(f"  {m['method']} × {m['count']}  {_ms(m['duration_us'])}{outside}")

    errors = summary["errors"]
    lines.append("")
    lines.append("錯誤：" + ("無" if not errors else f"{len(errors)} 個"))
    for e in errors:
        lines.append(f"  {_offset(e['offset_us'])}  {e['service']}  {e['operation']}：{e['message']}{_where(e)}")

    outside = summary["outside_subtree"]
    lines.append("")
    lines.append("不在 invoke_agent 子樹的 span：" + ("無" if not outside["count"] else f"{outside['count']} 個"))
    for g in outside["groups"]:
        lines.append(f"  {g['service']}  {g['operation']} × {g['count']}  {_ms(g['duration_us'])}")

    urls = summary["urls"]
    lines.append("")
    lines.append("網址")
    lines.append(f"  OpenObserve  {urls['openobserve'] or '（沒給 OpenObserve 位址與 org）'}")
    if urls["langfuse"]:
        lines.append(f"  Langfuse     {urls['langfuse']}")
    return "\n".join(lines) + "\n"
