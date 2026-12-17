"""單子驗收 1–5：golden、節點順序、模型呼叫與 token 合計、錯誤、標籤與 Langfuse 網址。

golden 從真 trace 的夾具經命令列產生（替身 API、時間用 UTC），比的是使用者看到的整份文字。
"""
from __future__ import annotations

import json
import os
import random
import re
from datetime import UTC
from typing import Any

import pytest
from trace_support import ENV, GOLDEN, LABELS, LANGFUSE, FakeApi, load_rows

from dev.trace.cli import run
from dev.trace.render import render_text
from dev.trace.spans import parse_span
from dev.trace.summary import Links, NoAgentRoot, summarize

SUBGRAPH = "3f69b3dcaa3383a383ae832716a94e5f"
DENIED = "1153a230a641a905d77b7c9060a39822"
#: 「現在」放在夾具之後一天內，--lookback-days 的時間窗包得住
NOW_US = 1796979056238862 + 3_600_000_000

CASES = {
    "subgraph_labeled": (SUBGRAPH, ["--labels", str(LABELS), *LANGFUSE]),
    "denied": (DENIED, []),
}


def _cli(trace_id: str, extra: list[str], rows: list[dict[str, Any]], *, as_json: bool = False) -> tuple[int, str, str]:
    out: list[str] = []
    err: list[str] = []
    api = FakeApi({trace_id: rows})
    argv = [trace_id, "--utc", *extra, *(["--json"] if as_json else [])]
    code = run(argv, env=ENV, api=api, now_us=lambda: NOW_US, out=out.append, err=err.append)
    return code, "".join(out), "".join(err)


def _golden(name: str, text: str) -> str:
    path = GOLDEN / name
    if os.environ.get("DEV_TRACE_UPDATE_GOLDEN") == "1":
        path.write_text(text, encoding="utf-8")
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("case", sorted(CASES))
def test_text_matches_golden_and_is_stable(case: str) -> None:
    trace_id, extra = CASES[case]
    rows = load_rows("subgraph" if trace_id == SUBGRAPH else "denied")
    code, first, err = _cli(trace_id, extra, rows)
    assert code == 0, err
    assert first == _golden(f"{case}.txt", first)
    _, second, _ = _cli(trace_id, extra, rows)
    assert second == first


def test_json_matches_golden_and_has_the_same_fields(subgraph_rows: list[dict[str, Any]]) -> None:
    trace_id, extra = CASES["subgraph_labeled"]
    code, text, err = _cli(trace_id, extra, subgraph_rows, as_json=True)
    assert code == 0, err
    assert text == _golden("subgraph_labeled.json", text)
    data = json.loads(text)
    assert list(data) == ["trace_id", "start_ns", "start_utc", "agent_duration_us", "trace_duration_us", "span_count",
                          "roots", "nodes", "model_calls", "model_totals", "tool_calls", "tool_totals",
                          "mcp_requests", "errors", "outside_subtree", "urls"]


def test_golden_has_no_identifying_text() -> None:
    """golden 與夾具只能有假的主機（.invalid）。"""
    for path in [*GOLDEN.iterdir(), *(GOLDEN.parent / "fixtures").iterdir()]:
        hosts = re.findall(r"https?://([^/\s\"?]+)", path.read_text(encoding="utf-8"))
        assert all(h.endswith(".invalid") for h in hosts), f"{path.name} 有不是 .invalid 的主機：{hosts}"


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_order_follows_start_time_not_api_order(subgraph_rows: list[dict[str, Any]], seed: int) -> None:
    trace_id, extra = CASES["subgraph_labeled"]
    _, expected, _ = _cli(trace_id, extra, subgraph_rows)
    shuffled = list(subgraph_rows)
    random.Random(seed).shuffle(shuffled)
    assert shuffled != subgraph_rows
    _, actual, _ = _cli(trace_id, extra, shuffled)
    assert actual == expected


def test_nodes_are_listed_by_start_time(subgraph_rows: list[dict[str, Any]]) -> None:
    summary = summarize([parse_span(r) for r in reversed(subgraph_rows)])
    offsets = [n["offset_us"] for n in summary["nodes"]]
    assert offsets == sorted(offsets)
    assert [n["id"] for n in summary["nodes"] if n["kind"] == "node"] == [
        "intercept_turn", "classify_intent", "ask", "ask:prep", "ask:ask", "ask:ask:model", "ask:ask:tool",
        "ask:ask:answer",
    ]


# ---- 模型呼叫：合成的 trace，N 次呼叫各配一個閘道 span ------------------------------------

def _span(span_id: str, parent: str | None, start_us: int, duration_us: int, operation: str,
          **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "trace_id": "0" * 31 + "1", "span_id": span_id, "start_time": start_us * 1000,
        "end_time": (start_us + duration_us) * 1000, "duration": duration_us, "service_name": "fake-agent",
        "operation_name": operation, "span_kind": "1", "span_status": "UNSET", "events": "[]",
    }
    if parent:
        row["reference_parent_span_id"] = parent
    row.update(extra)
    return row


def _agent(*children: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _span("root", None, 1_000, 10_000, "invoke_agent LangGraph", gen_ai_operation_name="invoke_agent",
              gen_ai_agent_name="LangGraph"),
        _span("wf", "root", 1_001, 9_998, "LangGraph.workflow", gen_ai_operation_name="invoke_agent"),
        *children,
    ]


def _model_call(n: int, start: int, tokens: tuple[int, int]) -> list[dict[str, Any]]:
    """一次模型呼叫在真資料裡長這樣：LLM span 與 HTTP client span 是兄弟，閘道的 SERVER span 掛在後者底下。"""
    usage = {"gen_ai_usage_input_tokens": tokens[0], "gen_ai_usage_output_tokens": tokens[1],
             "gen_ai_usage_total_tokens": sum(tokens)}
    return [
        _span(f"llm{n}", "task", start, 1_000, "ChatOpenAI.chat", span_kind="3", gen_ai_operation_name="chat",
              gen_ai_request_model="fake-alias", **usage),
        _span(f"http{n}", "task", start + 10, 980, "POST", span_kind="3"),
        _span(f"gw{n}", f"http{n}", start + 20, 950, "POST /v1/chat/completions", span_kind="2",
              service_name="fake-gateway", gen_ai_operation_name="chat", gen_ai_request_model="fake-model", **usage),
    ]


def test_model_calls_count_each_call_once_and_totals_are_sums() -> None:
    tokens = [(100, 10), (200, 20), (300, 33)]
    rows = _agent(_span("task", "wf", 1_002, 9_000, "execute_task model", gen_ai_operation_name="task",
                        gen_ai_task_name="model"))
    for i, pair in enumerate(tokens):
        rows += _model_call(i, 1_100 + i * 2_000, pair)
    summary = summarize([parse_span(r) for r in rows])
    totals = summary["model_totals"]
    assert totals["count"] == len(tokens)  # 閘道 span 不重複計次
    assert totals["input_tokens"] == sum(t[0] for t in tokens)
    assert totals["output_tokens"] == sum(t[1] for t in tokens)
    assert totals["total_tokens"] == sum(map(sum, tokens)) == sum(c["total_tokens"] for c in summary["model_calls"])
    assert [c["gateway_duration_us"] for c in summary["model_calls"]] == [950, 950, 950]
    assert [c["model"] for c in summary["model_calls"]] == ["fake-model"] * 3
    text = render_text(summary, tz=UTC)
    assert "模型呼叫：3 次" in text
    assert "合計  輸入 600 / 輸出 63 / 合計 663 tokens  3.0 ms" in text


def test_gateway_without_client_span_counts_as_a_call() -> None:
    rows = _agent(_span("gw", "wf", 1_100, 500, "POST /v1/chat/completions", span_kind="2",
                        gen_ai_operation_name="chat", gen_ai_usage_input_tokens=7, gen_ai_usage_output_tokens=3))
    summary = summarize([parse_span(r) for r in rows])
    assert summary["model_totals"]["count"] == 1
    assert summary["model_calls"][0]["total_tokens"] == 10


# ---- 錯誤 -----------------------------------------------------------------------------

def test_error_span_is_listed_with_its_message(denied_rows: list[dict[str, Any]]) -> None:
    code, text, _ = _cli(DENIED, [], denied_rows)
    assert code == 0
    assert "錯誤：1 個\n" in text
    assert "demo-agent  GET：HTTP 401  於 check_role" in text


def test_no_error_says_none(subgraph_rows: list[dict[str, Any]]) -> None:
    _, text, _ = _cli(SUBGRAPH, [], subgraph_rows)
    assert "\n錯誤：無\n" in text


def test_error_message_comes_from_status_and_exception_events() -> None:
    events = json.dumps([{"name": "exception", "exception.type": "FakeError", "exception.message": "假的失敗",
                          "exception.stacktrace": "不該印出來"}])
    rows = _agent(_span("bad", "wf", 1_100, 50, "tools/call fake_tool", span_status="ERROR",
                        status_message="FakeError: 假的失敗", events=events, mcp_method_name="tools/call",
                        gen_ai_tool_name="fake_tool"))
    summary = summarize([parse_span(r) for r in rows])
    assert summary["errors"][0]["message"] == "FakeError: 假的失敗"
    text = render_text(summary, tz=UTC)
    assert "錯誤：1 個" in text and "不該印出來" not in text
    assert "1. fake_tool  0.1 ms  錯誤" in text


def test_spans_outside_the_agent_subtree_are_counted_and_marked(denied_rows: list[dict[str, Any]]) -> None:
    """graph 之前連 MCP 的 span 不在 invoke_agent 子樹裡：要算進來，也要標出來。"""
    _, text, _ = _cli(DENIED, [], denied_rows)
    assert "server/discover × 1  792.2 ms，1 次（子樹外）" in text
    assert "不在 invoke_agent 子樹的 span：16 個" in text


# ---- 標籤與網址 -------------------------------------------------------------------------

def test_labels_shown_when_given_ids_otherwise(subgraph_rows: list[dict[str, Any]]) -> None:
    _, labeled, _ = _cli(SUBGRAPH, ["--labels", str(LABELS)], subgraph_rows)
    _, plain, _ = _cli(SUBGRAPH, [], subgraph_rows)
    assert "  N0 攔截檢查  2.4 ms" in labeled
    assert "  N2 問答流程  161.3 ms" in labeled
    assert "    準備 問題  0.7 ms" in labeled  # 標籤裡的換行併成空白
    assert "↳ 要攔截嗎" in labeled
    assert "  ask:ask:model  113.4 ms" in labeled  # 沒宣告的照舊顯示 id
    assert "  intercept_turn  2.4 ms" in plain and "攔截檢查" not in plain
    assert "↳ route_after_intercept" in plain


def test_labels_file_from_env(subgraph_rows: list[dict[str, Any]]) -> None:
    out: list[str] = []
    env = {**ENV, "DEV_TRACE_NODE_LABELS": str(LABELS)}
    run([SUBGRAPH, "--utc"], env=env, api=FakeApi({SUBGRAPH: subgraph_rows}), now_us=lambda: NOW_US,
        out=out.append, err=lambda _: None)
    assert "N0 攔截檢查" in "".join(out)


def test_langfuse_url_only_with_project_id(subgraph_rows: list[dict[str, Any]]) -> None:
    _, with_project, _ = _cli(SUBGRAPH, LANGFUSE, subgraph_rows)
    _, without, err = _cli(SUBGRAPH, [], subgraph_rows)
    assert ("  Langfuse     https://langfuse.invalid/project/demo-project/traces/"
            f"{SUBGRAPH}?timestamp=2026-12-08T06%3A26%3A46.993Z") in with_project
    assert "Langfuse" not in without and err == ""


def test_url_time_units() -> None:
    """start_time 是奈秒、畫面網址的 from/to 是微秒；換錯不會報錯，只會開到空的頁面。"""
    rows = _agent()
    summary = summarize([parse_span(r) for r in rows],
                        links=Links(openobserve_url="http://openobserve.invalid/", org="demo-org",
                                    langfuse_project_id="p"))
    assert summary["urls"]["openobserve"] == (
        "http://openobserve.invalid/web/traces/trace-details?stream=default&trace_id=" + "0" * 31 + "1"
        f"&from={1_000 - 60_000_000}&to={11_000 + 60_000_000}&org_identifier=demo-org")
    assert summary["urls"]["langfuse"].endswith("?timestamp=1970-01-01T00%3A00%3A00.001Z")


def test_trace_without_invoke_agent_is_not_summarized() -> None:
    rows = [_span("only", None, 1_000, 10, "GET /healthz")]
    with pytest.raises(NoAgentRoot):
        summarize([parse_span(r) for r in rows])
    out: list[str] = []
    err: list[str] = []
    code = run(["0" * 31 + "1"], env=ENV, api=FakeApi({"0" * 31 + "1": rows}), now_us=lambda: NOW_US,
               out=out.append, err=err.append)
    assert code == 1 and out == [] and "沒有 invoke_agent" in "".join(err)


def test_labels_also_name_the_node_of_errors_and_calls(denied_rows: list[dict[str, Any]]) -> None:
    _, text, _ = _cli(DENIED, ["--labels", str(LABELS)], denied_rows)
    assert "demo-agent  GET：HTTP 401  於 N1 檢查角色" in text


def test_middleware_nodes_are_marked_technical_and_tools_carry_their_label() -> None:
    """create_agent 的迴圈：middleware 節點標技術層；標籤檔的 `[tools]` 名字跟著工具呼叫。"""
    from dev.trace.labels import parse_labels

    rows = _agent(
        _span("m", "wf", 1_002, 1_000, "execute_task model", gen_ai_operation_name="task", gen_ai_task_name="model"),
        _span("lim", "wf", 2_100, 10, "execute_task ModelCallLimitMiddleware.before_model",
              gen_ai_operation_name="task", gen_ai_task_name="ModelCallLimitMiddleware.before_model"),
        _span("t", "wf", 2_200, 500, "execute_task tools", gen_ai_operation_name="task", gen_ai_task_name="tools"),
        _span("call", "t", 2_210, 400, "tools/call fake_search", mcp_method_name="tools/call"),
    )
    labels = parse_labels({"tools": {"fake_search": {"label": "查關鍵字", "target": "keyword"}}}, "labels.toml")
    summary = summarize([parse_span(r) for r in rows], labels=labels)
    layers = {n["id"]: n.get("layer") for n in summary["nodes"] if n["kind"] == "node"}
    assert layers == {"model": None, "ModelCallLimitMiddleware.before_model": "technical", "tools": None}
    assert [(c["name"], c.get("label")) for c in summary["tool_calls"]] == [("fake_search", "查關鍵字")]


# ---- kit `NodeObserver` 的欄位：有才印，沒接的輸出不變 -------------------------------------

def test_observed_fields_print_queue_run_outcome_and_first_token() -> None:
    rows = _agent(
        _span("t1", "wf", 1_002, 4_000, "execute_task ask", gen_ai_operation_name="task", gen_ai_task_name="ask",
              kit_node_outcome="success", kit_queue_duration_ms=3500, kit_node_retries=0,
              kit_correlation_id="fake-call-001"),
        _span("llm0", "t1", 1_100, 2_000, "ChatOpenAI.chat", span_kind="3", gen_ai_operation_name="chat",
              gen_ai_request_model="fake-model", kit_llm_time_to_first_token_ms=640),
        _span("t2", "wf", 5_100, 1_000, "execute_task fail", gen_ai_operation_name="task", gen_ai_task_name="fail",
              span_status="ERROR", kit_node_outcome="error", error_type="KeyError", kit_node_retries=2),
    )
    rows[1]["kit_correlation_id"] = "fake-call-001"
    summary = summarize([parse_span(r) for r in rows])
    ask, fail = summary["nodes"]
    assert (ask["outcome"], ask["queue_ms"], ask["retries"]) == ("success", 3500, 0)
    assert (fail["outcome"], fail["error_type"], fail["retries"]) == ("error", "KeyError", 2)
    assert "queue_ms" not in fail
    assert summary["model_calls"][0]["ttft_ms"] == 640
    assert summary["correlation_id"] == "fake-call-001"
    text = render_text(summary, tz=UTC)
    assert "關聯編號  fake-call-001" in text
    assert "ask  排隊 3500.0 ms / 執行 4.0 ms  success" in text
    assert "fail  排隊 — / 執行 1.0 ms  error KeyError，重試 2 次" in text
    assert "2.0 ms（首字 640.0 ms）" in text


def test_without_observed_fields_nodes_print_as_before() -> None:
    rows = _agent(_span("t1", "wf", 1_002, 4_000, "execute_task ask", gen_ai_operation_name="task",
                        gen_ai_task_name="ask"))
    summary = summarize([parse_span(r) for r in rows])
    assert set(summary["nodes"][0]) == {"kind", "id", "label", "depth", "offset_us", "duration_us", "error"}
    assert "correlation_id" not in summary
    assert "ask  4.0 ms" in render_text(summary, tz=UTC)
