"""路由設定點：遮蔽重試與略過、空集合產出、關卡、挑版本與定稿處理，以及合併、抽取、選範例拿到的輸入。

每個設定點都有一條「沒設定時與 v0.26.0 相同」的測試，再各有正反測試。
"""
from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import pytest
from dev.docflow import (
    CheckResult,
    Collection,
    CombineContext,
    Example,
    FieldSpec,
    Group,
    InMemoryDocStore,
    Item,
    Level,
    LlmExtractor,
    Output,
    Result,
    Review,
    Skipped,
    TreeCombiner,
    Verdict,
    build_inner_graph,
    describe,
)
from dev.docflow.graph import FINALIZE_ROUND, _accepts
from dev.docflow.parts import Extraction
from dev.graphdoc import cli
from docflow_docs import HERE, README, ROUTED, flowchart
from docflow_fixtures import (
    FIXED,
    AppendMark,
    FakeModel,
    MaskDigits,
    MaxLength,
    first_review,
    fixed_empty_output,
    make_config,
    meeting_collection,
)
from langgraph.checkpoint.memory import InMemorySaver

# ── 共用替身 ────────────────────────────────────────────


class Spy(FakeModel):
    """記下每次送進模型的文字。"""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.seen: list[str] = []

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        self.seen.append(input[-1].content)
        return await super().ainvoke(input, config)


class Flaky:
    """每件前 `fails` 次丟例外，之後照 MaskDigits 遮蔽。`empty_ids` 的件回空字串，`broken_ids` 的件一直丟。"""

    def __init__(self, fails: int = 0, *, empty_ids: frozenset[str] = frozenset(),
                 broken_ids: frozenset[str] = frozenset()) -> None:
        self.fails = fails
        self.empty_ids = empty_ids
        self.broken_ids = broken_ids
        self.calls: dict[str, int] = {}

    def redact(self, item: Item) -> Item:
        n = self.calls[item.id] = self.calls.get(item.id, 0) + 1
        if item.id in self.broken_ids or n <= self.fails:
            raise RuntimeError(f"暫時失敗：{item.text}")
        if item.id in self.empty_ids:
            return replace(item, text="  ")
        return MaskDigits().redact(item)


async def _run(config: Any, cid: str = "m1") -> tuple[InMemoryDocStore, dict[str, Any], Result]:
    store = InMemoryDocStore()
    state = await build_inner_graph(config, store).ainvoke({"source": cid})
    result = await store.result(cid)
    assert result is not None
    return store, state, result


def _graph_shape(config: Any) -> tuple[list[str], set[tuple[str, str, str | None]]]:
    graph = describe(build_inner_graph(config, InMemoryDocStore()))
    return ([n.id for n in graph.graph_nodes()],
            {(e.source, e.target, e.condition) for e in graph.graph_edges()})


# ── 沒設定時與 v0.26.0 相同 ─────────────────────────────

V026_NODES = ["__start__", "load", "redact", "group", "select_examples", "summarize", "combine", "extract",
              "rule_check", "judge", "aggregate", "revise", "output", "fail", "__end__"]


def test_default_graph_has_no_new_nodes() -> None:
    nodes, edges = _graph_shape(make_config({}, FakeModel()))
    assert nodes == V026_NODES
    plain = {(s, t) for s, t, _ in edges}
    assert {("combine", "extract"), ("revise", "rule_check"), ("aggregate", "output")} <= plain
    assert not any(t in {"gate", "empty", "finalize"} for _, t in plain)


async def test_default_redact_does_not_retry() -> None:
    redactor = Flaky(fails=1)
    model = FakeModel()
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model, redactor=redactor))
    assert result.verdict is Verdict.FAIL and result.error == "遮蔽失敗：RuntimeError"
    assert max(redactor.calls.values()) == 1
    assert model.total == 0


async def test_default_empty_item_fails_whole_collection() -> None:
    model = FakeModel()
    redactor = Flaky(empty_ids=frozenset({"m1-0001"}))
    _, state, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model, redactor=redactor))
    assert result.verdict is Verdict.FAIL and result.error == "遮蔽失敗：1 件回空字串"
    assert result.skipped == () and "skipped" not in state
    assert model.total == 0


async def test_default_empty_collection_fails() -> None:
    model = FakeModel()
    empty = Collection(id="m0", kind="k")
    _, _, result = await _run(make_config({"m0": empty}, model), "m0")
    assert result.verdict is Verdict.FAIL and result.error == "沒有任何項目"
    assert model.total == 0


async def test_default_output_picks_best_review() -> None:
    # 第 0 輪不過、第 1 輪改寫後過：照 v0.26.0 從通過的版本裡挑，也就是第 1 輪
    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, FakeModel(fix_needed=1)))
    assert [r.verdict for r in result.reviews] == [Verdict.REVISE, Verdict.PASS]
    assert result.output_id == result.reviews[1].output_id


# ── ① 遮蔽重試與略過 ────────────────────────────────────


@pytest.mark.parametrize(("retries", "verdict"), [(2, Verdict.PASS), (1, Verdict.FAIL)])
async def test_redact_retries(retries: int, verdict: Verdict) -> None:
    redactor = Flaky(fails=2)
    model = FakeModel()
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model, redactor=redactor,
                                          redact_retries=retries))
    assert result.verdict is verdict
    assert max(redactor.calls.values()) == retries + 1
    if verdict is Verdict.FAIL:
        assert result.error == "遮蔽失敗：RuntimeError" and model.total == 0


async def test_skipped_item_never_reaches_later_nodes() -> None:
    model = Spy()
    secret = "m1-0002"
    redactor = Flaky(empty_ids=frozenset({secret}))
    store, state, result = await _run(make_config({"m1": meeting_collection("m1", 5)}, model, redactor=redactor,
                                                  on_empty_item="skip"))
    assert result.verdict is Verdict.PASS
    assert result.skipped == (Skipped(item_id=secret, reason="遮蔽回空字串"),)
    assert state["skipped"] == {secret: "遮蔽回空字串"}
    assert model.seen and not any(secret in text for text in model.seen)
    assert any("m1-0003" in text for text in model.seen)           # 其他件照跑
    assert secret not in {i.id for i in await store.redacted("m1")}


async def test_skip_record_has_no_original_text() -> None:
    redactor = Flaky(empty_ids=frozenset({"m1-0001"}))
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, FakeModel(), redactor=redactor,
                                          on_empty_item="skip"))
    assert "第 1 項待辦" not in repr(result.skipped)


async def test_all_skipped_without_empty_output_fails_with_record() -> None:
    model = FakeModel()
    ids = frozenset(f"m1-{n:04d}" for n in range(3))
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model,
                                          redactor=Flaky(empty_ids=ids), on_empty_item="skip"))
    assert result.verdict is Verdict.FAIL and result.error == "沒有任何項目"
    assert {s.item_id for s in result.skipped} == ids
    assert model.total == 0


async def test_all_skipped_goes_to_empty_output() -> None:
    model = FakeModel()
    ids = frozenset(f"m1-{n:04d}" for n in range(3))
    store, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model,
                                              redactor=Flaky(empty_ids=ids), on_empty_item="skip",
                                              empty_output=fixed_empty_output))
    assert result.verdict is Verdict.PASS and model.total == 0
    assert {s.item_id for s in result.skipped} == ids
    assert (await store.output(result.output_id or "")).text == "本批沒有內容"


async def test_fail_after_skip_keeps_skip_record() -> None:
    # 先略過 m1-0001，後面 m1-0002 重試用完整個集合 fail：略過紀錄要在
    redactor = Flaky(empty_ids=frozenset({"m1-0001"}), broken_ids=frozenset({"m1-0002"}))
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 4)}, FakeModel(), redactor=redactor,
                                          on_empty_item="skip", redact_retries=1))
    assert result.verdict is Verdict.FAIL and result.error == "遮蔽失敗：RuntimeError"
    assert result.skipped == (Skipped(item_id="m1-0001", reason="遮蔽回空字串"),)
    assert redactor.calls["m1-0002"] == 2


async def test_same_thread_default_run_does_not_keep_old_skip_record() -> None:
    store, collections = InMemoryDocStore(), {"m1": meeting_collection("m1", 3)}
    saver, run = InMemorySaver(), {"configurable": {"thread_id": "t"}}
    skip = make_config(collections, FakeModel(), redactor=Flaky(empty_ids=frozenset({"m1-0001"})),
                       on_empty_item="skip")
    await build_inner_graph(skip, store, checkpointer=saver).ainvoke({"source": "m1"}, run)
    assert (await store.result("m1")).skipped  # type: ignore[union-attr]
    await build_inner_graph(make_config(collections, FakeModel()), store, checkpointer=saver).ainvoke(
        {"source": "m1"}, run)
    assert (await store.result("m1")).skipped == ()  # type: ignore[union-attr]


def test_config_rejects_bad_values() -> None:
    with pytest.raises(ValueError, match="redact_retries"):
        make_config({}, FakeModel(), redact_retries=-1)
    with pytest.raises(ValueError, match="on_empty_item"):
        make_config({}, FakeModel(), on_empty_item="drop")
    with pytest.raises(ValueError, match="gates_after_finalize"):
        make_config({}, FakeModel(), gates_after_finalize=(MaxLength(1),))


# ── ② 空集合產出 ────────────────────────────────────────


async def test_empty_output_without_model_calls() -> None:
    model = FakeModel()
    seen: list[Collection] = []

    def empty_output(collection: Collection) -> Output:
        seen.append(collection)
        return fixed_empty_output(collection)

    store, state, result = await _run(make_config({"m0": Collection(id="m0", kind="k", missing=("來源甲",))}, model,
                                                  empty_output=empty_output), "m0")
    assert model.total == 0
    assert state["status"] == "pass"
    assert result.verdict is Verdict.PASS and result.reviews == () and result.missing == ("來源甲",)
    out = await store.output(result.output_id or "")
    assert out.text == "本批沒有內容" and out.level is Level.FINAL and out.collection_id == "m0"
    assert seen[0].items == () and seen[0].attachments == ()


async def test_empty_output_not_used_when_groups_exist() -> None:
    model = FakeModel()
    _, _, result = await _run(make_config({"m1": meeting_collection("m1", 3)}, model,
                                          empty_output=fixed_empty_output))
    assert result.verdict is Verdict.PASS and model.total > 0
    assert result.output_id != "m1:empty"


# ── ③ 關卡 ──────────────────────────────────────────────


async def test_gate_after_combine_blocks_before_extract_and_judge() -> None:
    model = FakeModel()
    store, _, result = await _run(make_config({"m1": meeting_collection("m1")}, model,
                                                  gates_after_combine=(MaxLength(3),)))
    assert result.verdict is Verdict.FAIL
    assert result.error == "關卡不過：gate.max_length：超過 3 字"
    assert model.calls["docflow.combine"] > 0
    assert model.calls["docflow.extract"] == 0 and model.calls["docflow.judge"] == 0
    checks = await store.checks("m1", 0)
    assert [c.check_id for c in checks] == ["gate.max_length"]


async def test_gate_after_combine_passes_through() -> None:
    model = FakeModel()
    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, model,
                                              gates_after_combine=(MaxLength(10_000),)))
    assert result.verdict is Verdict.PASS and model.calls["docflow.judge"] == 1
    assert "gate.max_length" in {c.check_id for c in result.reviews[0].results}


class NoFixedMark:
    def check(self, output: Output) -> CheckResult:
        ok = FIXED not in output.text
        return CheckResult(check_id="gate.no_mark", passed=ok, reason="" if ok else "有標記")


async def test_gate_after_revise_blocks() -> None:
    model = FakeModel(fix_needed=1)
    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, model,
                                          gates_after_revise=(NoFixedMark(),)))
    assert result.verdict is Verdict.FAIL and result.error == "關卡不過：gate.no_mark：有標記"
    assert model.calls["docflow.revise"] == 1
    assert model.calls["docflow.judge"] == 1        # 只有第 0 輪評審，改寫版沒進評審


async def test_gate_after_revise_passes_back_to_rule_check() -> None:
    model = FakeModel(fix_needed=1)
    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, model,
                                          gates_after_revise=(MaxLength(10_000),)))
    assert result.verdict is Verdict.PASS
    assert [r.round for r in result.reviews] == [0, 1]
    assert "gate.max_length" in {c.check_id for c in result.reviews[1].results}
    assert model.calls["docflow.extract"] == 1          # 改寫後回規則檢查，不回抽取


async def test_revise_gate_does_not_run_after_combine() -> None:
    # 只設改寫後的關卡：合併後直接抽取，第 0 輪不被它擋
    model = FakeModel()
    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, model,
                                          gates_after_revise=(MaxLength(1),)))
    assert result.verdict is Verdict.PASS


async def test_changed_gates_are_not_reused_from_previous_run() -> None:
    store = InMemoryDocStore()
    collections = {"m1": meeting_collection("m1")}
    await build_inner_graph(make_config(collections, FakeModel(), gates_after_combine=(MaxLength(10_000),)),
                            store).ainvoke({"source": "m1"})
    assert (await store.result("m1")).verdict is Verdict.PASS  # type: ignore[union-attr]
    await build_inner_graph(make_config(collections, FakeModel(), gates_after_combine=(MaxLength(3),)),
                            store).ainvoke({"source": "m1"})
    assert (await store.result("m1")).verdict is Verdict.FAIL  # type: ignore[union-attr]


# ── ④ 挑版本與定稿處理 ──────────────────────────────────


async def test_custom_select_review_is_used() -> None:
    picked: list[Sequence[Review]] = []

    def select(reviews: Sequence[Review]) -> Review:
        picked.append(reviews)
        return first_review(reviews)

    _, _, result = await _run(make_config({"m1": meeting_collection("m1")}, FakeModel(fix_needed=1),
                                          select_review=select))
    assert len(picked[0]) == 2
    assert result.output_id == result.reviews[0].output_id          # 預設會挑第 1 輪


async def test_select_review_must_return_one_of_given() -> None:
    def bogus(reviews: Sequence[Review]) -> Review:
        return replace(reviews[0], score=-1.0)

    with pytest.raises(ValueError, match="select_review"):
        await _run(make_config({"m1": meeting_collection("m1")}, FakeModel(), select_review=bogus))


async def test_finalize_output_is_written() -> None:
    store, state, result = await _run(make_config({"m1": meeting_collection("m1")}, FakeModel(),
                                                  finalize=AppendMark(), gates_after_finalize=(MaxLength(10_000),)))
    assert result.verdict is Verdict.PASS
    out = await store.output(result.output_id or "")
    assert out.text.endswith("（定稿）") and state["output_id"] == out.id
    assert out.fields == (await store.output(result.reviews[0].output_id)).fields
    assert [c.check_id for c in await store.checks("m1", FINALIZE_ROUND)] == ["gate.max_length"]


async def test_finalize_then_gate_blocks() -> None:
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, FakeModel(), finalize=AppendMark("長" * 50))
    graph = build_inner_graph(config, store)
    await graph.ainvoke({"source": "m1"})
    base = await store.output((await store.result("m1")).output_id or "")  # type: ignore[union-attr]
    limit = len(base.text) - 50 + 10          # 原本的產出過得了，接上 50 字後過不了
    config = replace(config, gates_after_finalize=(MaxLength(limit),))
    _, _, result = await _run(config)
    assert result.verdict is Verdict.FAIL and result.output_id is None
    assert result.error == f"關卡不過：gate.max_length：超過 {limit} 字"


# ── A、E：合併拿得到集合資訊，抽取拿得到合併的欄位 ─────────


class ContextCombiner:
    def __init__(self, kind: str = "甲類") -> None:
        self.kind = kind
        self.contexts: list[CombineContext] = []

    def settings(self) -> str:
        return self.kind          # 合併給的欄位跟著它變：照 README，影響產出的參數放進 settings()

    async def run(self, outputs: Sequence[Output], budget: int, context: CombineContext) -> Output:
        self.contexts.append(context)
        return Output(id="", collection_id="", level=Level.COMBINE, text="合併：" + "／".join(o.text for o in outputs),
                      fields={"kind": self.kind})


class CombinedAwareExtractor:
    def __init__(self) -> None:
        self.seen: list[Mapping[str, Any]] = []

    async def run(self, text: str, schema: Sequence[FieldSpec], sources: Mapping[str, str], *,
                  combined: Output) -> Extraction:
        self.seen.append(dict(combined.fields))
        return Extraction(fields={**combined.fields, "topic": "主題"})


async def test_changed_combined_fields_rerun_extract() -> None:
    store, collections = InMemoryDocStore(), {"m1": meeting_collection("m1")}
    extractor = CombinedAwareExtractor()
    for kind in ("甲類", "乙類"):
        config = make_config(collections, FakeModel(), combiner=ContextCombiner(kind), extractor=extractor)
        await build_inner_graph(config, store).ainvoke({"source": "m1"})
    assert extractor.seen == [{"kind": "甲類"}, {"kind": "乙類"}]


class LabelGrouper:
    def __init__(self, label: str) -> None:
        self.label = label

    def group(self, items: Sequence[Item]) -> list[Group]:
        return [Group(id=f"{items[0].collection_id}:g0", item_ids=tuple(i.id for i in items), label=self.label)]


async def test_changed_combine_context_reruns_combine() -> None:
    store, collections = InMemoryDocStore(), {"m1": meeting_collection("m1", 5)}
    combiner = ContextCombiner()
    for label in ("一", "二"):
        config = make_config(collections, FakeModel(), combiner=combiner, grouper=LabelGrouper(label))
        await build_inner_graph(config, store).ainvoke({"source": "m1"})
    assert [c.group_labels for c in combiner.contexts] == [("一",), ("二",)]


class Forwarding:
    """把呼叫原樣轉給內層實作的包裝器：收 `**kwargs`，但內層沒有選用參數。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def run(self, *args: Any, **kwargs: Any) -> Any:
        return await self.inner.run(*args, **kwargs)


async def test_forwarding_wrappers_get_no_optional_arguments() -> None:
    model = FakeModel()
    config = make_config({"m1": meeting_collection("m1")}, model, combiner=Forwarding(TreeCombiner(model, fan_in=4)),
                         extractor=Forwarding(LlmExtractor(model)))
    _, _, result = await _run(config)
    assert result.verdict is Verdict.PASS


class _Named:
    async def run(self, a: int, *, context: int = 0) -> None: ...


async def _positional(a: int, context: int) -> None: ...


async def _kwargs_only(*args: Any, **kwargs: Any) -> None: ...


@pytest.mark.parametrize(("method", "expected"), [
    (_Named().run, True), (_positional, True), (functools.partial(_positional, 1), True),
    (_kwargs_only, False), (print, False),
], ids=["bound-keyword-only", "positional", "partial", "kwargs", "builtin"])
def test_accepts_only_named_parameters(method: Any, expected: bool) -> None:
    assert _accepts(method, "context") is expected


async def test_combiner_gets_context_and_extractor_gets_combined_fields() -> None:
    combiner, extractor = ContextCombiner(), CombinedAwareExtractor()
    redactor = Flaky(empty_ids=frozenset({"m1-0005"}))
    store, state, result = await _run(make_config({"m1": meeting_collection("m1")}, FakeModel(), redactor=redactor,
                                                  on_empty_item="skip", combiner=combiner, extractor=extractor))
    ctx = combiner.contexts[0]
    assert ctx.item_count == 60                                     # 略過的不扣
    assert len(ctx.group_labels) == len(state["group_ids"]) > 1
    assert ctx.group_labels == tuple([(await store.group("m1", g)).label for g in state["group_ids"]])
    assert extractor.seen == [{"kind": "甲類"}]
    assert (await store.output(result.reviews[0].output_id)).fields == {"kind": "甲類", "topic": "主題"}


# ── B：選範例拿不到原文 ──────────────────────────────────


class SpySelector:
    def __init__(self) -> None:
        self.seen: list[Collection] = []

    def select(self, collection: Collection, k: int, exclude: frozenset[str]) -> list[Example]:
        self.seen.append(collection)
        return []


async def test_example_selector_only_sees_redacted_items() -> None:
    selector = SpySelector()
    await _run(make_config({"m1": meeting_collection("m1", 5)}, FakeModel(), example_selector=selector, examples_k=1))
    got = selector.seen[0]
    assert got.items and got.attachments == ()
    assert not any("5550" in i.text for i in got.items)            # 原文的分機號碼被遮掉


# ── 圖上看得到 ──────────────────────────────────────────


def test_routed_graphdoc_check_is_green() -> None:
    assert cli.run(["--project", "docflow_docs:ROUTED", "--out", str(HERE), "--check"]) == 0
    chart = (HERE / f"{ROUTED.slug}.md").read_text(encoding="utf-8").split("## 流程圖", 1)[1]
    for text in ("docflow.gate 關卡", "docflow.empty 空集合產出", "docflow.finalize 定稿處理",
                 "合併後關卡全過", "改寫後關卡全過", "關卡有阻擋項不過", "沒有任何組（含全部被略過）",
                 "處理後關卡全過", "處理後關卡有阻擋項不過"):
        assert text in chart, text


def test_readme_shows_routed_diagram() -> None:
    readme = README.read_text(encoding="utf-8")
    assert f"<!-- graphdoc:{ROUTED.slug} -->\n```mermaid{flowchart(ROUTED.slug)}```" in readme, \
        "README 的圖跟 docflow_inner_routed.md 不同：PYTHONPATH=docflow/tests uv run python -m docflow_docs 重產"
