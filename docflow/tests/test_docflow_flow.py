"""全流程：假的會議紀錄集合跑內層圖，產出摘要、欄位與審稿結果；改寫輪數 0、1、2。"""
from __future__ import annotations

from typing import Any

import pytest
from docflow_fixtures import FIXED, TOPIC, FakeModel, make_config, meeting_collection
from langgraph.checkpoint.memory import InMemorySaver

from dev.docflow import InMemoryDocStore, Level, Verdict, build_inner_graph


async def _run(model: FakeModel, max_revisions: int, *, n_items: int = 60,
               missing: tuple[str, ...] = ()) -> tuple[InMemoryDocStore, dict[str, Any]]:
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1", n_items, missing=missing)}, model,
                         max_revisions=max_revisions)
    graph = build_inner_graph(config, store, checkpointer=InMemorySaver())
    state = await graph.ainvoke({"source": "m1"}, {"configurable": {"thread_id": "t1"}})
    return store, state


async def test_full_flow_writes_summary_fields_and_review() -> None:
    model = FakeModel(fix_needed=0)
    store, state = await _run(model, 1, missing=("附件包 3",))

    result = store.result("m1")
    assert result is not None and result.verdict is Verdict.PASS
    final = store.output(result.output_id or "")
    assert final.level is Level.FINAL
    assert final.text.startswith("合併摘要：")
    assert final.fields == {"topic": TOPIC, "owner": None}       # owner 的引文是編的，被清掉
    assert final.evidence["topic"][0].item_id == "m1-0000"
    assert [r.verdict for r in result.reviews] == [Verdict.PASS]
    assert result.missing == ("附件包 3",)
    # 60 件依時間切成幾組，每組一次摘要；合併是樹狀
    assert model.calls["docflow.summarize"] == len(state["group_ids"]) > 1
    assert model.calls["docflow.revise"] == 0


@pytest.mark.parametrize(("max_revisions", "verdicts", "revise_calls"), [
    (0, [Verdict.HIGH_RISK], 0),
    (1, [Verdict.REVISE, Verdict.HIGH_RISK], 1),
    (2, [Verdict.REVISE, Verdict.REVISE, Verdict.HIGH_RISK], 2),
])
async def test_revision_rounds_stop_at_limit(max_revisions: int, verdicts: list[Verdict],
                                             revise_calls: int) -> None:
    model = FakeModel(fix_needed=9)          # 永遠不過
    store, state = await _run(model, max_revisions)

    result = store.result("m1")
    assert result is not None
    print("輪數", max_revisions, [(r.round, r.verdict.value, r.score) for r in result.reviews])
    assert [r.verdict for r in result.reviews] == verdicts
    assert model.calls["docflow.revise"] == revise_calls
    assert model.calls["docflow.judge"] == max_revisions + 1
    assert result.verdict is Verdict.HIGH_RISK
    assert state["status"] == "high_risk"


async def test_revision_passes_and_best_version_is_kept() -> None:
    model = FakeModel(fix_needed=1)          # 改一次就過
    store, _ = await _run(model, 2)

    result = store.result("m1")
    assert result is not None
    assert [r.verdict for r in result.reviews] == [Verdict.REVISE, Verdict.PASS]
    assert model.calls["docflow.revise"] == 1
    chosen = store.output(result.output_id or "")
    assert chosen.round == 1 and chosen.text.endswith(FIXED)
    assert chosen.fields["topic"] == TOPIC    # 改寫沿用欄位
    assert result.reviews[1].score > result.reviews[0].score


async def test_rerun_skips_unchanged_steps() -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, model)
    graph = build_inner_graph(config, store)
    await graph.ainvoke({"source": "m1"})
    first = dict(model.calls)
    await graph.ainvoke({"source": "m1"})

    # 摘要、合併、抽取沿用；審稿每次都跑
    assert {k: v - first[k] for k, v in model.calls.items()} == {
        "docflow.summarize": 0, "docflow.combine": 0, "docflow.extract": 0, "docflow.judge": 1}


async def test_empty_collection_fails() -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    empty = meeting_collection("m0", 1)
    config = make_config({"m0": empty.__class__(id="m0", kind=empty.kind)}, model)
    state = await build_inner_graph(config, store).ainvoke({"source": "m0"})

    assert state["status"] == "fail"
    result = store.result("m0")
    assert result is not None and result.error == "沒有任何項目"
    assert model.total == 0
