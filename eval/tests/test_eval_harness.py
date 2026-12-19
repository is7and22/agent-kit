"""`run_all()` 的 `measurement_kind: capability_probe` 排除機制，見模組 docstring。

標成 capability_probe 的案例不能污染二元 pass/fail 計數，但仍要完整出現在
`results` 與 `summary.capability_probes` 裡。不跑真的 agent：`_FakeAdapter` 直接
回傳造好的 observations。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dev.eval.comparator import count_assertions
from dev.eval.harness import run_all


class _FakeAdapter:
    def __init__(self, outcomes: dict[str, bool]):
        self._outcomes = outcomes

    async def run_case(self, case: dict, *, verbose: bool = False) -> list[dict]:
        presence = "explicit" if self._outcomes[case["id"]] else "absent"
        return [{"turn_index": 0, "state": {"field": {"presence": presence}}, "events": []}]


def _case(case_id: str, *, measurement_kind: str | None = None) -> dict:
    metadata = {"title": case_id, "bucket": "test"}
    if measurement_kind is not None:
        metadata["measurement_kind"] = measurement_kind
    return {
        "id": case_id,
        "input": {"turns": [{"role": "user", "content": "x"}]},
        "expected_output": {"per_turn": [{"turn": 0, "assert": ["field.presence=explicit"]}]},
        "metadata": metadata,
    }


def _write_cases(tmp_path: Path, items: list[dict]) -> Path:
    path = tmp_path / "cases.v1.json"
    path.write_text(json.dumps({"version": "v1", "items": items}), encoding="utf-8")
    return path


async def test_capability_probe_excluded_from_headline_pass_fail(tmp_path):
    cases_path = _write_cases(
        tmp_path, [_case("R-1"), _case("P-1", measurement_kind="capability_probe")]
    )
    adapter = _FakeAdapter({"R-1": True, "P-1": False})

    report = await run_all(cases_path, adapter)

    assert report["summary"]["total"] == 1
    assert report["summary"]["passed"] == 1
    assert report["summary"]["failed"] == 0
    assert report["summary"]["capability_probes"] == [{"id": "P-1", "passed_this_run": False}]

    probe_result = next(r for r in report["results"] if r["id"] == "P-1")
    assert probe_result["passed"] is False  # 這次沒過——但沒有拖累上面的 headline
    assert probe_result["measurement_kind"] == "capability_probe"


async def test_no_capability_probes_leaves_summary_shaped_as_before(tmp_path):
    cases_path = _write_cases(tmp_path, [_case("R-1"), _case("R-2")])
    adapter = _FakeAdapter({"R-1": True, "R-2": False})

    report = await run_all(cases_path, adapter)

    assert report["summary"] == {"total": 2, "passed": 1, "failed": 1, "capability_probes": []}


# ---- extra_events ----

class _EventAdapter:
    """回傳固定事件、記錄 run_case 被呼叫幾次。"""

    def __init__(self, event: str):
        self._event = event
        self.calls = 0

    async def run_case(self, case: dict, *, verbose: bool = False) -> list[dict]:
        self.calls += 1
        return [{"turn_index": 0, "state": {"field": {"presence": "explicit"}},
                 "events": [{"event": self._event}]}]


async def test_run_all_accepts_extra_events(tmp_path):
    cases_path = _write_cases(tmp_path, [_case("R-1")])
    report = await run_all(
        cases_path, _EventAdapter("step_skipped"),
        extra_events={"step_skipped": "假事件：測試用"},
    )
    assert report["summary"]["passed"] == 1


async def test_run_all_without_extra_events_rejects_project_event(tmp_path):
    cases_path = _write_cases(tmp_path, [_case("R-1")])
    with pytest.raises(ValueError, match="未登記的事件名稱"):
        await run_all(cases_path, _EventAdapter("step_skipped"))


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"field_asked": "改寫共用說明"}, "已是共用事件"),
        ({"step_skipped": " "}, "沒有說明"),
        ({1: "假說明"}, "非空字串"),
    ],
)
async def test_bad_extra_events_raise_before_any_case(tmp_path, extra, match):
    cases_path = _write_cases(tmp_path, [_case("R-1"), _case("R-2")])
    adapter = _EventAdapter("field_asked")
    with pytest.raises(ValueError, match=match):
        await run_all(cases_path, adapter, extra_events=extra)
    assert adapter.calls == 0


async def test_report_carries_commit_and_claimed_checkpoints(tmp_path):
    """graphdoc 的印證指令讀這兩個欄位；沒給就是 None 與空 list，不猜。"""
    claimed = _case("R-1")
    claimed["metadata"]["checkpoints"] = ["hallucination"]
    cases_path = _write_cases(tmp_path, [claimed, _case("R-2")])
    adapter = _FakeAdapter({"R-1": True, "R-2": True})

    report = await run_all(cases_path, adapter, commit="abc1234")
    assert report["commit"] == "abc1234"
    assert [r["checkpoints"] for r in report["results"]] == [["hallucination"], []]
    assert (await run_all(cases_path, adapter))["commit"] is None


@pytest.mark.parametrize(("expected", "count"), [
    ({}, 0),
    ({"pending_policy_assert": {"policy": "p", "asserts": ["a=1"]}}, 0),
    ({"per_turn": [{"turn": 0, "assert": ["a=1"], "events": ["e"], "events_absent": ["f"]}],
      "final_assert": ["b=2"], "never": ["g"]}, 5),
])
def test_count_assertions_counts_only_what_can_fail(expected, count):
    assert count_assertions(expected) == count
