"""全流程：假的會議紀錄集合跑內層圖，產出摘要、欄位與審稿結果；改寫輪數 0、1、2。"""
from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from docflow_fixtures import FIXED, TOPIC, FakeModel, make_config, meeting_collection
from langgraph.checkpoint.memory import InMemorySaver

from dev.docflow import (
    Example,
    InMemoryDocStore,
    Item,
    Level,
    LlmExtractor,
    LlmSummarizer,
    PoolExampleSelector,
    TreeCombiner,
    Verdict,
    build_inner_graph,
)
from dev.docflow.graph import EXTRACT_CHECK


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

    result = await store.result("m1")
    assert result is not None and result.verdict is Verdict.PASS
    final = await store.output(result.output_id or "")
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

    result = await store.result("m1")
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

    result = await store.result("m1")
    assert result is not None
    assert [r.verdict for r in result.reviews] == [Verdict.REVISE, Verdict.PASS]
    assert model.calls["docflow.revise"] == 1
    chosen = await store.output(result.output_id or "")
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
    result = await store.result("m0")
    assert result is not None and result.error == "沒有任何項目"
    assert model.total == 0


class AlwaysRevise:
    """寫錯的彙總：輪數用完還是回 REVISE。上限要由建構器守住。"""

    def decide(self, results: object, round: int) -> Verdict:
        return Verdict.REVISE


@pytest.mark.parametrize("max_revisions", [0, 1, 2])
async def test_builder_enforces_round_limit_even_if_aggregator_does_not(max_revisions: int) -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, model, max_revisions=max_revisions,
                         aggregator=AlwaysRevise())
    state = await build_inner_graph(config, store).ainvoke({"source": "m1"})

    result = await store.result("m1")
    assert result is not None
    assert [r.verdict for r in result.reviews] == [Verdict.REVISE] * max_revisions + [Verdict.HIGH_RISK]
    assert model.calls["docflow.revise"] == max_revisions
    assert state["status"] == "high_risk"


class RenamedModel(FakeModel):
    """同樣的回答，換一個模型名稱：換模型要重算。"""

    model_name = "fake-model-2"


class KeepDigits:
    """不遮數字的規則：換遮蔽規則後要重算。"""

    def redact(self, item: Item) -> Item:
        return item


@pytest.mark.parametrize(("change", "recomputed"), [
    ({"redactor": KeepDigits()}, {"docflow.summarize", "docflow.extract"}),
    ({"extractor": "budget"}, {"docflow.extract"}),
    ({"combiner": "fan_in"}, {"docflow.combine"}),
    ({"summarizer": "other-model"}, {"docflow.summarize"}),
])
async def test_rerun_recomputes_when_settings_change(change: dict[str, Any], recomputed: set[str]) -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    collections = {"m1": meeting_collection("m1")}
    await build_inner_graph(make_config(collections, model), store).ainvoke({"source": "m1"})
    first = dict(model.calls)

    swap: dict[str, Any] = {
        "budget": LlmExtractor(model, source_budget=500), "fan_in": TreeCombiner(model, fan_in=2),
        "other-model": LlmSummarizer(RenamedModel()),
    }
    overrides = {k: swap.get(v, v) if isinstance(v, str) else v for k, v in change.items()}
    await build_inner_graph(make_config(collections, model, **overrides), store).ainvoke({"source": "m1"})
    other = overrides.get("summarizer")
    calls = Counter(model.calls) + (Counter(other.model.calls) if other else Counter())

    rerun = {k for k in ("docflow.summarize", "docflow.combine", "docflow.extract") if calls[k] > first[k]}
    assert recomputed <= rerun


async def test_switching_eval_and_prod_never_reuses_the_other_modes_summaries() -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    collections = {"m1": meeting_collection("m1")}
    pool = PoolExampleSelector((Example(id="e-self", collection_id="m1", source="本集合原文", summary="本集合摘要"),
                                Example(id="e-a", collection_id="other-a", source="甲原文", summary="甲摘要")))

    async def run(eval_mode: bool) -> dict[str, str]:
        config = make_config(collections, model, example_selector=pool, examples_k=1, eval_mode=eval_mode)
        state = await build_inner_graph(config, store).ainvoke({"source": "m1"})
        return dict(state["group_outputs"])

    evaluated = await run(True)
    produced = await run(False)
    again = await run(True)

    assert set(evaluated.values()).isdisjoint(produced.values())   # 範例不同，產出不同
    assert again == evaluated                                      # 回到評估模式，用回評估模式那份
    assert all([(await store.output(oid)).text for oid in again.values()])


class BrokenExtract(FakeModel):
    """抽取回應永遠解析不了。"""

    def _answer(self, name: str, text: str) -> str:
        return "抱歉，我做不到" if name == "docflow.extract" else super()._answer(name, text)


async def test_unparseable_extraction_blocks_and_is_retried_next_run() -> None:
    model = BrokenExtract()
    store = InMemoryDocStore()
    graph = build_inner_graph(make_config({"m1": meeting_collection("m1")}, model), store)
    await graph.ainvoke({"source": "m1"})

    result = await store.result("m1")
    assert result is not None and result.verdict is Verdict.HIGH_RISK
    assert all(any(c.check_id == EXTRACT_CHECK and not c.passed for c in r.results) for r in result.reviews)
    await graph.ainvoke({"source": "m1"})
    assert model.calls["docflow.extract"] == 2              # 失敗的那次沒記冪等鍵
