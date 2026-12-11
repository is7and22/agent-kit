"""單子驗收 6：「最新一筆」，以及 search API 的請求形狀。"""
from __future__ import annotations

import io
import json
import urllib.request
from typing import Any

import pytest
from trace_support import ENV, FakeApi, load_rows

from dev.trace.cli import run
from dev.trace.client import PAGE_SIZE, OpenObserve, fetch_trace, latest_trace_id

NOW_US = 1796979056238862 + 3_600_000_000
SUBGRAPH = "3f69b3dcaa3383a383ae832716a94e5f"
OLD, NEW = "a" * 32, "b" * 32


def test_latest_picks_the_trace_whose_root_is_newest() -> None:
    """子圖的 invoke_agent 開始得比根晚：舊 trace 的子圖 span 比新 trace 的根還晚，不能被它騙走。"""
    rows = [
        {"trace_id": OLD, "start_time": 1_000},   # 舊 trace 的根
        {"trace_id": NEW, "start_time": 2_000},   # 新 trace 的根
        {"trace_id": OLD, "start_time": 3_000},   # 舊 trace 子圖裡的 invoke_agent
    ]
    assert latest_trace_id(FakeApi(latest_rows=rows), stream="default", service=None, start_us=0, end_us=1) == NEW


def test_latest_query_filters_service_and_window() -> None:
    api = FakeApi(latest_rows=[])
    assert latest_trace_id(api, stream="default", service="fake'svc", start_us=10, end_us=20) is None
    call = api.calls[0]
    assert "operation_name LIKE 'invoke_agent%'" in call["sql"]
    assert "service_name = 'fake''svc'" in call["sql"]  # 單引號跳脫
    assert (call["start_us"], call["end_us"]) == (10, 20)


def test_latest_cli_summarizes_the_newest_trace() -> None:
    rows = load_rows("subgraph")
    roots = [{"trace_id": OLD, "start_time": 1}, {"trace_id": SUBGRAPH, "start_time": 1796711206993214543}]
    api = FakeApi({SUBGRAPH: rows}, latest_rows=roots)
    out: list[str] = []
    code = run(["--latest", "--minutes", "5", "--utc"], env={**ENV, "DEV_TRACE_SERVICE": "demo-agent"}, api=api,
               now_us=lambda: NOW_US, out=out.append, err=lambda _: None)
    assert code == 0
    assert f"trace id  {SUBGRAPH}\n" in "".join(out)
    assert "service_name = 'demo-agent'" in api.calls[0]["sql"]
    assert api.calls[0]["start_us"] == NOW_US - 5 * 60_000_000


def test_latest_not_found_says_so_and_prints_no_summary() -> None:
    out: list[str] = []
    err: list[str] = []
    code = run(["--latest", "--minutes", "5"], env={**ENV, "DEV_TRACE_SERVICE": "demo-agent"}, api=FakeApi(),
               now_us=lambda: NOW_US, out=out.append, err=err.append)
    assert code == 1
    assert out == []
    assert "".join(err) == "找不到：最近 5 分鐘內服務 demo-agent 沒有 invoke_agent 的提問\n"


def test_unknown_trace_id_says_not_found() -> None:
    out: list[str] = []
    err: list[str] = []
    code = run(["c" * 32], env=ENV, api=FakeApi(), now_us=lambda: NOW_US, out=out.append, err=err.append)
    assert code == 1 and out == [] and "找不到：trace" in "".join(err)


def test_malformed_trace_id_is_a_usage_error() -> None:
    err: list[str] = []
    code = run(["x' OR 1=1 --"], env=ENV, api=FakeApi(), now_us=lambda: NOW_US, out=lambda _: None, err=err.append)
    assert code == 2 and "十六進位" in "".join(err)


def test_missing_settings_is_a_config_error() -> None:
    err: list[str] = []
    code = run([SUBGRAPH], env={}, now_us=lambda: NOW_US, out=lambda _: None, err=err.append)
    assert code == 2 and "OPENOBSERVE_URL" in "".join(err)


def test_fetch_trace_pages_until_a_short_page() -> None:
    rows = load_rows("subgraph")
    many = [dict(r, span_id=f"{i:016x}") for i, r in enumerate(rows * ((PAGE_SIZE // len(rows)) + 2))]
    api = FakeApi({SUBGRAPH: many})
    spans = fetch_trace(api, stream="default", trace_id=SUBGRAPH, start_us=0, end_us=1)
    assert len(spans) == len(many)
    assert [c["offset"] for c in api.calls] == [0, PAGE_SIZE, 2 * PAGE_SIZE][: len(api.calls)]
    assert len(api.calls) == len(many) // PAGE_SIZE + 1


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def test_openobserve_request_shape() -> None:
    seen: list[urllib.request.Request] = []

    def opener(request: urllib.request.Request, timeout: float) -> _Response:
        seen.append(request)
        return _Response(json.dumps({"hits": [{"trace_id": NEW}]}).encode())

    api = OpenObserve("http://openobserve.invalid/", "demo-org", "Basic ZmFrZTpmYWtl", opener=opener)
    hits = api.search("SELECT 1", start_us=5, end_us=9, offset=0, size=10)
    assert hits == [{"trace_id": NEW}]
    request = seen[0]
    assert request.full_url == "http://openobserve.invalid/api/demo-org/_search?type=traces"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Basic ZmFrZTpmYWtl"
    assert request.data is not None
    assert json.loads(request.data) == {"query": {"sql": "SELECT 1", "start_time": 5, "end_time": 9, "from": 0,
                                                   "size": 10}}


def test_openobserve_rejects_non_http_url() -> None:
    with pytest.raises(ValueError):
        OpenObserve("file:///etc/passwd", "demo-org", "Basic x")
