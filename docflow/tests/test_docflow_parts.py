"""各部分的預設實作。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from dev.docflow import (
    CheckResult,
    ConcatCombiner,
    DefaultAggregator,
    DefaultGrouper,
    FieldMatch,
    FieldSpec,
    Item,
    Level,
    LlmExtractor,
    MapReduceCombiner,
    Output,
    RefineCombiner,
    Result,
    RubricItem,
    StepJudge,
    TreeCombiner,
    Verdict,
)
from dev.docflow.defaults import OUTPUT_CHECK


class Echo:
    """回固定答案，記下每次收到的提示詞。"""

    def __init__(self, answer: str = "合併") -> None:
        self.answer = answer
        self.prompts: list[str] = []

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> AIMessage:
        self.prompts.append(input[-1].content)
        return AIMessage(content=self.answer)


T0 = datetime(2030, 3, 1, 8, 0)


def _items(n: int, *, timed: bool = True, field: str | None = None) -> list[Item]:
    return [Item(id=f"i{k:03d}", collection_id="c", seq=k, text=f"第 {k} 件",
                 time=T0 + timedelta(hours=k) if timed else None,
                 fields={"room": "A" if k % 2 else "B"} if field else {}) for k in range(n)]


def _outputs(*texts: str) -> list[Output]:
    return [Output(id=f"o{n}", collection_id="c", level=Level.GROUP, text=t) for n, t in enumerate(texts)]


# ── 分組 ─────────────────────────────────────────────


def test_small_batch_is_one_group() -> None:
    groups = DefaultGrouper(single_group_below=20).group(_items(19))
    assert [len(g.item_ids) for g in groups] == [19]


def _per_day(counts: list[int]) -> list[Item]:
    items, seq = [], 0
    for day, count in enumerate(counts):
        for k in range(count):
            items.append(Item(id=f"i{seq:03d}", collection_id="c", seq=seq, text="x",
                              time=T0 + timedelta(days=day, minutes=k)))
            seq += 1
    return items


@pytest.mark.parametrize(("per_day", "sizes"), [
    ([12, 8], [10, 10]),          # 一天超過上限就切；切下的 2 併不進前一段，跟後一天的 8 併
    ([2, 3, 9], [5, 9]),          # 小段相鄰併起來；5 跟 9 併會超過上限
    ([10, 1], [10, 1]),           # 併了超過上限就不併
])
def test_time_segments_by_day_with_cap_and_merge(per_day: list[int], sizes: list[int]) -> None:
    groups = DefaultGrouper(max_per_segment=10, merge_below=3, single_group_below=0).group(_per_day(per_day))
    assert [len(g.item_ids) for g in groups] == sizes


def test_items_without_time_go_last() -> None:
    items = _items(6) + [Item(id="z", collection_id="c", seq=99, text="沒時間")]
    groups = DefaultGrouper(max_per_segment=10, merge_below=0, single_group_below=0).group(items)
    assert groups[-1].item_ids == ("z",)
    assert groups[-1].label == "（沒有時間）"


def test_group_by_field() -> None:
    groups = DefaultGrouper(by_field="room", single_group_below=0).group(_items(6, field="room"))
    assert [g.label.split()[0] for g in groups] == ["B", "A"]
    assert all(len(g.item_ids) == 3 for g in groups)


def test_group_ids_are_stable() -> None:
    grouper = DefaultGrouper(max_per_segment=5, single_group_below=0)
    assert grouper.group(_items(12)) == grouper.group(list(reversed(_items(12))))


# ── 合併 ─────────────────────────────────────────────


async def test_single_output_skips_model() -> None:
    model = Echo()
    out = await TreeCombiner(model).run(_outputs("只有一份"), 1000)
    assert out.text == "只有一份" and model.prompts == []


async def test_tree_combines_in_layers() -> None:
    model = Echo()
    out = await TreeCombiner(model, fan_in=2).run(_outputs("a", "b", "c", "d", "e"), 1000)
    assert out.text == "合併" and out.level is Level.COMBINE
    assert len(model.prompts) == 4      # 5 → 3 → 2 → 1


async def test_tree_respects_budget() -> None:
    model = Echo("x")
    await TreeCombiner(model, fan_in=10).run(_outputs("aaaa", "bbbb", "cccc"), 8)
    assert all("cccc" not in p or "aaaa" not in p for p in model.prompts)


async def test_map_reduce_over_budget_raises() -> None:
    with pytest.raises(ValueError, match="TreeCombiner"):
        await MapReduceCombiner(Echo()).run(_outputs("a" * 10, "b" * 10), 15)


async def test_refine_is_sequential() -> None:
    model = Echo()
    await RefineCombiner(model).run(_outputs("a", "b", "c"), 1000)
    assert len(model.prompts) == 2


async def test_concat_needs_no_model() -> None:
    out = await ConcatCombiner().run(_outputs("a", "b"), 1000)
    assert out.text == "a\n\nb"


# ── 抽取 ─────────────────────────────────────────────


@pytest.mark.parametrize(("quote", "item_id", "kept"), [
    ("負責人：  丙", "i1", True),         # 空白不同仍算對得上
    ("負責人：丁", "i1", False),          # 編出來的引文
    ("負責人：丙", "i2", False),          # 引文在別件
    ("", "i1", False),                     # 沒引文
])
async def test_extractor_drops_values_whose_quote_does_not_match(quote: str, item_id: str, kept: bool) -> None:
    answer = json.dumps({"fields": {"owner": {"value": "丙", "item_id": item_id, "quote": quote}}},
                        ensure_ascii=False)
    got = await LlmExtractor(Echo(answer)).run("摘要", [FieldSpec("owner", "負責人")],
                                               {"i1": "會中決定負責人：丙。", "i2": "其他"})
    assert got.fields["owner"] == ("丙" if kept else None)
    assert ("owner" in got.evidence) is kept


async def test_extractor_unparseable_answer_gives_empty_fields() -> None:
    got = await LlmExtractor(Echo("不是 JSON")).run("摘要", [FieldSpec("owner", "負責人")], {"i1": "x"})
    assert got.fields == {"owner": None}
    assert got.error                     # 跟「模型說沒有」分得開


async def test_extractor_no_value_is_not_an_error() -> None:
    answer = json.dumps({"fields": {"owner": None}})
    got = await LlmExtractor(Echo(answer)).run("摘要", [FieldSpec("owner", "負責人")], {"i1": "x"})
    assert got.fields == {"owner": None} and got.error == ""


# ── 評審 ─────────────────────────────────────────────

RUBRIC = [RubricItem("grounded", "有依據"), RubricItem("tone", "語氣", blocking=False)]
OUT = Output(id="o", collection_id="c", level=Level.FINAL, text="摘要")


async def test_score_mode_uses_threshold() -> None:
    answer = json.dumps({"results": [{"id": "grounded", "score": 0.8}, {"id": "tone", "score": 0.5}]})
    got = await StepJudge(Echo(answer), mode="score", threshold=0.7).judge(OUT, "原文", RUBRIC)
    assert [(r.check_id, r.passed, r.blocking) for r in got] == [("grounded", True, True), ("tone", False, False)]


@pytest.mark.parametrize("answer", ["壞掉", json.dumps({"results": [{"id": "tone", "passed": True}]})])
async def test_missing_or_broken_judgement_fails(answer: str) -> None:
    got = await StepJudge(Echo(answer)).judge(OUT, "原文", RUBRIC)
    assert got[0].check_id == "grounded" and not got[0].passed


async def test_non_numeric_score_fails_instead_of_raising() -> None:
    answer = json.dumps({"results": [{"id": "grounded", "score": "high"}, {"id": "tone", "score": 0.9}]})
    got = await StepJudge(Echo(answer), mode="score").judge(OUT, "原文", RUBRIC)
    assert [(r.check_id, r.passed) for r in got] == [("grounded", False), ("tone", True)]
    assert "不是數字" in got[0].reason


async def test_judge_prompt_has_fixed_steps() -> None:
    model = Echo(json.dumps({"results": []}))
    await StepJudge(model, steps=("步驟甲", "步驟乙")).judge(OUT, "原文", RUBRIC)
    assert "1. 步驟甲\n2. 步驟乙" in model.prompts[0]


# ── 彙總與實驗 ─────────────────────────────────────────


def _r(check_id: str, passed: bool, blocking: bool = True) -> CheckResult:
    return CheckResult(check_id=check_id, passed=passed, blocking=blocking)


@pytest.mark.parametrize(("results", "round", "verdict"), [
    ([_r("a", True), _r("w", False, blocking=False)], 0, Verdict.PASS),
    ([_r("a", False)], 0, Verdict.REVISE),
    ([_r("a", False)], 1, Verdict.HIGH_RISK),
    ([_r("a", True), _r(OUTPUT_CHECK, False)], 0, Verdict.FAIL),
])
def test_aggregator(results: list[CheckResult], round: int, verdict: Verdict) -> None:
    assert DefaultAggregator(max_revisions=1).decide(results, round) is verdict


def test_field_match() -> None:
    out = Output(id="o", collection_id="c", level=Level.FINAL, text="", fields={"topic": "季度  排程", "owner": None})
    result = Result(collection_id="c", verdict=Verdict.PASS, output_id="o")
    got = FieldMatch().compare(result, out, {"verdict": "pass", "fields": {"topic": "季度 排程", "owner": "丙"}})
    assert [(c.check_id, c.passed) for c in got] == [("verdict", True), ("field.topic", True), ("field.owner", False)]
