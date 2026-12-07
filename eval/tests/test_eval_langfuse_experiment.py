"""`run_experiment_from_report`：client 由呼叫端注入，`None` 代表未啟用。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("langfuse")

from dev.eval.langfuse_experiment import run_experiment_from_report  # noqa: E402

_REPORT = {
    "results": [
        {"id": "C-001", "passed": True, "divergences": []},
        {"id": "C-002", "passed": False, "divergences": [{}], "first_divergence_turn": 0},
    ]
}


class _FakeDataset:
    def __init__(self, item_ids: list[str]) -> None:
        self.items = [SimpleNamespace(id=i) for i in item_ids]
        self.calls: list[dict[str, Any]] = []

    def run_experiment(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        outputs = [kwargs["task"](item=item) for item in self.items]
        self.scores = [kwargs["evaluators"][0](output=o) for o in outputs]
        return SimpleNamespace(
            run_name=kwargs["run_name"], dataset_run_id="run-1",
            dataset_run_url="https://example.org/run-1",
        )


def test_no_client_means_disabled() -> None:
    assert run_experiment_from_report(
        client=None, dataset_name="d", report=_REPORT, run_name="r",
    ) is None


def test_results_are_looked_up_not_rerun() -> None:
    dataset = _FakeDataset(["C-001", "C-002"])
    client: Any = SimpleNamespace(get_dataset=lambda name: dataset)

    out = run_experiment_from_report(client=client, dataset_name="d", report=_REPORT, run_name="r")

    assert out == {"run_name": "r", "dataset_run_id": "run-1", "dataset_run_url": "https://example.org/run-1"}
    assert [s.value for s in dataset.scores] == [1, 0]


def test_no_matching_item_skips() -> None:
    dataset = _FakeDataset(["X-1"])
    client: Any = SimpleNamespace(get_dataset=lambda name: dataset)

    assert run_experiment_from_report(client=client, dataset_name="d", report=_REPORT, run_name="r") is None
    assert dataset.calls == []
