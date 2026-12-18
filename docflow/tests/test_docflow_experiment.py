"""外層圖：讀帶版本的資料集，逐集合跑內層圖，對參考答案逐項判定，彙整報告。"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from docflow_fixtures import TOPIC, FakeModel, make_config, meeting_collection

from dev.docflow import Example, InMemoryDocStore, PoolExampleSelector, build_experiment_graph


def _case(cid: str, topic: str) -> dict:
    return {"id": f"case-{cid}", "input": {"source": cid, "collection_id": cid},
            "expected_output": {"verdict": "pass", "fields": {"topic": topic}},
            "metadata": {"title": f"假會議 {cid}"}}


def _write(dir_: Path, version: int, cases: list[dict]) -> None:
    (dir_ / f"cases.v{version}.json").write_text(
        json.dumps({"version": f"v{version}", "items": cases}, ensure_ascii=False), encoding="utf-8")


async def test_experiment_runs_each_collection_and_reports(tmp_path: Path) -> None:
    _write(tmp_path, 1, [_case("m1", "舊版")])
    _write(tmp_path, 2, [_case("m1", TOPIC), _case("m2", "別的主題")])
    seen_examples: list[str] = []

    class Spy(PoolExampleSelector):
        def select(self, collection, k, exclude):  # type: ignore[no-untyped-def]
            picked = super().select(collection, k, exclude)
            seen_examples.extend(f"{collection.id}:{e.collection_id}" for e in picked)
            return picked

    pool = [Example(id=f"e-{c}", collection_id=c, source="原文", summary="摘要") for c in ("m1", "m2")]
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({c: meeting_collection(c) for c in ("m1", "m2")}, model,
                         example_selector=Spy(pool), examples_k=2)
    graph = build_experiment_graph(config, store, report_dir=tmp_path / "results",
                                   now=lambda: datetime(2030, 1, 1, tzinfo=UTC))

    state = await graph.ainvoke({"dataset_path": str(tmp_path)})

    assert state["dataset_version"] == "v2"                 # 目錄挑版本號最大的
    assert (state["total"], state["passed"]) == (2, 1)
    report = await store.report(state["run_tag"])
    rows = {r["id"]: r for r in report["results"]}
    assert rows["case-m1"]["passed"] and not rows["case-m2"]["passed"]
    assert [c["id"] for c in rows["case-m2"]["checks"]] == ["verdict", "field.topic"]
    assert json.loads(Path(state["report_path"]).read_text(encoding="utf-8"))["summary"] == report["summary"]
    # 實驗一律是評估模式：每個集合都選不到自己
    assert sorted(seen_examples) == ["m1:m2", "m2:m1"]


async def test_empty_dataset_still_reports(tmp_path: Path) -> None:
    _write(tmp_path, 1, [])
    model = FakeModel()
    store = InMemoryDocStore()
    graph = build_experiment_graph(make_config({}, model), store,
                                   now=lambda: datetime(2030, 1, 1, tzinfo=UTC))

    state = await graph.ainvoke({"dataset_path": str(tmp_path)})

    assert (state["total"], state["passed"]) == (0, 0)
    assert (await store.report(state["run_tag"]))["summary"]["total"] == 0
    assert model.total == 0
