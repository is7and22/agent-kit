"""釘住兩個 Langfuse 模組對 Langfuse Cloud 現行 API 的行為。

Langfuse Cloud 在 2026-11-16 移除了 v3 的 dataset run API（`/api/public/datasets/{name}/runs`、
`/api/public/dataset-run-items`），experiment 改由 OTel span 上的 `langfuse.experiment.*`
屬性合成。這組測試用真的 SDK client，HTTP 換成替身：已移除的端點一律回 410，其餘
回最小的合法回應，再斷言模組實際打了哪些端點、回傳什麼。

SDK 版本會決定結果：`run_experiment()` 從 langfuse 5.0 起改走 OTel，4.x 以前是逐筆
`POST /api/public/dataset-run-items`。這裡跑的是 lockfile 鎖的版本；換了大版本，
這組測試要跟著重看。
"""
from __future__ import annotations

import json
import subprocess as _sp
import uuid
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langfuse")

import httpx  # noqa: E402
from langfuse import Langfuse  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from dev.eval import langfuse_sync  # noqa: E402
from dev.eval.langfuse_experiment import run_experiment_from_report  # noqa: E402

_T = "2026-01-01T00:00:00Z"
_DATASET = "fake-dataset"
_ITEM_IDS = ("FAKE-001", "FAKE-002")
_REPORT = {
    "results": [
        {"id": "FAKE-001", "passed": True, "divergences": []},
        {"id": "FAKE-002", "passed": False, "divergences": [{}], "first_divergence_turn": 0},
    ]
}
_INPUT = {"turns": [{"user": "假題目"}]}
_EXPECTED = {"final_assert": ["fake=1"]}


def _removed(path: str) -> bool:
    """2026-11-16 起 Cloud 移除的 v3 dataset run 端點"""
    return "dataset-run-items" in path or ("/datasets/" in path and "/runs" in path)


def _item_json(item_id: str) -> dict:
    return {
        "id": item_id, "status": "ACTIVE", "input": _INPUT, "expectedOutput": _EXPECTED,
        "metadata": {"review_status": "reviewed"}, "datasetId": "ds-fake", "datasetName": _DATASET,
        "createdAt": _T, "updatedAt": _T, "mediaReferences": [],
    }


@dataclass
class _FakeCloud:
    calls: list[tuple[str, str]] = field(default_factory=list)

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        self.calls.append((req.method, path))
        if _removed(path):
            return httpx.Response(410, json={"message": "removed"})
        if path == "/api/public/v2/datasets" or path.startswith("/api/public/v2/datasets/"):
            return httpx.Response(200, json={
                "id": "ds-fake", "name": _DATASET, "metadata": None,
                "projectId": "proj-fake", "createdAt": _T, "updatedAt": _T,
            })
        if path == "/api/public/dataset-items" and req.method == "GET":
            return httpx.Response(200, json={
                "data": [_item_json(i) for i in _ITEM_IDS],
                "meta": {"page": 1, "limit": 50, "totalItems": len(_ITEM_IDS), "totalPages": 1},
            })
        if path == "/api/public/dataset-items" and req.method == "POST":
            return httpx.Response(200, json=_item_json(json.loads(req.content)["id"]))
        if path == "/api/public/projects":
            return httpx.Response(200, json={"data": [{
                "id": "proj-fake", "name": "p", "organization": {"id": "o", "name": "o"}, "metadata": {},
            }]})
        return httpx.Response(200, json={})

    def paths(self) -> set[str]:
        return {p for _, p in self.calls}


@pytest.fixture
def cloud() -> _FakeCloud:
    return _FakeCloud()


@pytest.fixture
def spans() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def client(cloud: _FakeCloud, spans: InMemorySpanExporter) -> Iterator[Langfuse]:
    # SDK 依 public_key 共用資源（tracer、score 佇列）；每支測試換一個假 key，
    # 前一支 shutdown 才不會連帶關掉這一支。tracer_provider 自己給：不給的話 SDK 會
    # 設成 OTel 全域 provider，汙染其他讀當前 span 的測試
    lf = Langfuse(
        public_key=f"pk-lf-fake-{uuid.uuid4().hex}", secret_key="sk-lf-fake", base_url="http://langfuse.invalid",
        httpx_client=httpx.Client(transport=httpx.MockTransport(cloud.handler)),
        span_exporter=spans,
        tracer_provider=TracerProvider(),
    )
    yield lf
    lf.shutdown()


# ── langfuse_experiment ─────────────────────────────────────────────────────


def test_experiment_does_not_touch_removed_endpoints(client, cloud):
    """現行 SDK 的 `run_experiment()` 不打已移除的端點，experiment 走 OTel span。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        out = run_experiment_from_report(client=client, dataset_name=_DATASET, report=_REPORT, run_name="r")
    client.flush()

    assert not [p for p in cloud.paths() if _removed(p)]
    assert out is not None
    assert out["run_name"] == "r"
    # URL 指向新的 experiment 比較畫面，不是舊的 /datasets/{id}/runs/{run}
    assert "/experiments/results?baseline=" in out["dataset_run_url"]
    assert out["dataset_run_id"] in out["dataset_run_url"]


def test_experiment_items_carry_otel_experiment_attributes(client, spans):
    """新的 experiment 畫面靠這組屬性合成；item id 是 dataset item id。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        out = run_experiment_from_report(client=client, dataset_name=_DATASET, report=_REPORT, run_name="r")
    client.flush()

    attrs = [s.attributes or {} for s in spans.get_finished_spans()]
    tagged = [a for a in attrs if "langfuse.experiment.id" in a]
    assert tagged
    assert {a["langfuse.experiment.id"] for a in tagged} == {out["dataset_run_id"]}
    assert {a["langfuse.experiment.item.id"] for a in tagged} == set(_ITEM_IDS)
    assert {a["langfuse.experiment.dataset.id"] for a in tagged} == {"ds-fake"}


def test_experiment_item_trace_is_new_sdk_trace_not_agent_trace(client, spans):
    """每個 experiment item 連到的是 SDK 在這次呼叫新建的 trace（根 span
    `experiment-item-run`），不是當初被評的 agent 那一筆 trace：`task` 只查表，
    report 裡沒有 trace id，SDK 也沒有參數可以指定既有 trace。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        run_experiment_from_report(client=client, dataset_name=_DATASET, report=_REPORT, run_name="r")
    client.flush()

    finished = spans.get_finished_spans()
    roots = [s for s in finished if s.parent is None]
    assert {s.name for s in roots} == {"experiment-item-run"}
    assert len({s.context.trace_id for s in roots}) == len(_ITEM_IDS)
    # 每個 trace 裡的 span 都是 SDK 建的，沒有 agent 的 span
    names = {s.name for s in finished}
    assert names <= {"experiment-item-run", "experiment-item-task", "experiment-item-evaluation",
                     "case_passed_evaluator"}


def test_experiment_reads_current_result_fields(client):
    """模組讀 SDK 5 的 `experiment_id`、`experiment_url`，不碰會發 DeprecationWarning 的
    舊別名 `dataset_run_id`、`dataset_run_url`；SDK 拿掉別名時這裡不受影響。"""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        out = run_experiment_from_report(client=client, dataset_name=_DATASET, report=_REPORT, run_name="r")

    assert out is not None
    assert not [w for w in caught if "dataset_run_" in str(w.message)]


def test_missing_experiment_id_is_reported_as_skip_not_success(caplog):
    """上一版釘的現況：langfuse 4.x 的 `run_experiment()` 寫 `dataset-run-items` 失敗（例如
    Cloud 回 410）時 SDK 只記 error log，回傳的 id、url 是 `None`，模組照樣回傳 dict，
    呼叫端看起來是成功。現在依賴下限是 langfuse 5，4.x 裝不進來；模組另外檢查
    `experiment_id`，沒有就記 warning 並回傳 `None`，與「dataset 不存在」同一種略過。"""
    dataset = SimpleNamespace(
        items=[SimpleNamespace(id=i) for i in _ITEM_IDS],
        run_experiment=lambda **kw: SimpleNamespace(
            run_name=kw["run_name"], experiment_id=None, experiment_url=None,
        ),
    )
    client: Any = SimpleNamespace(get_dataset=lambda name: dataset)

    out = run_experiment_from_report(client=client, dataset_name=_DATASET, report=_REPORT, run_name="r")

    assert out is None
    assert any(
        r.levelname == "WARNING" and "沒有回傳 experiment id" in r.getMessage() for r in caplog.records
    )


# ── langfuse_sync ───────────────────────────────────────────────────────────

_SYNC_ENDPOINTS = {"/api/public/v2/datasets", f"/api/public/v2/datasets/{_DATASET}", "/api/public/dataset-items"}


def _git_cases(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _sp.run(["git", "init", "-q"], cwd=repo, check=True)
    _sp.run(["git", "config", "user.email", "test@example.org"], cwd=repo, check=True)
    _sp.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    cases = repo / "cases.v1.json"
    items = [{"id": i, "input": _INPUT, "expected_output": _EXPECTED,
              "metadata": {"review_status": "reviewed"}} for i in _ITEM_IDS]
    cases.write_text(json.dumps({"capability": "fake", "version": 1, "items": items, "sync": {}},
                                ensure_ascii=False), encoding="utf-8")
    _sp.run(["git", "add", "."], cwd=repo, check=True)
    _sp.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    return cases


def test_sync_uses_only_current_dataset_endpoints(tmp_path, client, cloud):
    """push、pull、check_drift 只用 v2 datasets 與 dataset-items，兩者都不在
    2026-11-16 移除的清單裡。"""
    cases = _git_cases(tmp_path)

    langfuse_sync.push(cases, client=client, dataset_name=_DATASET)
    langfuse_sync.pull(cases, client=client, dataset_name=_DATASET, out_path=tmp_path / "pulled.json")
    report = langfuse_sync.check_drift(cases, client=client, dataset_name=_DATASET)

    assert cloud.paths() <= _SYNC_ENDPOINTS
    assert report.ok is True
