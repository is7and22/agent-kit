"""`run_all()` 的 `measurement_kind: capability_probe` 排除機制，見模組 docstring。

標成 capability_probe 的案例不能污染二元 pass/fail 計數，但仍要完整出現在
`results` 與 `summary.capability_probes` 裡。不跑真的 agent：`_FakeAdapter` 直接
回傳造好的 observations。
"""
from __future__ import annotations

import json
from pathlib import Path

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
