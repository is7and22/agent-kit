"""遮蔽失敗不得送原文：丟例外與回空字串都要讓模型呼叫次數是 0、集合標 fail。"""
from __future__ import annotations

import pytest
from docflow_fixtures import EmptyRedactor, FakeModel, MaskDigits, RaisingRedactor, make_config, meeting_collection

from dev.docflow import Example, InMemoryDocStore, Item, PoolExampleSelector, Verdict, build_inner_graph
from dev.docflow.store import NotRedactedError


@pytest.mark.parametrize("redactor", [RaisingRedactor(), EmptyRedactor()], ids=["raises", "empty"])
async def test_redaction_failure_stops_collection_without_model_calls(redactor: object) -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, model, redactor=redactor)

    state = await build_inner_graph(config, store).ainvoke({"source": "m1"})

    assert model.total == 0
    assert state["status"] == "fail"
    result = await store.result("m1")
    assert result is not None and result.verdict is Verdict.FAIL and result.output_id is None
    assert "遮蔽失敗" in result.error
    assert "第 1 項待辦" not in result.error      # 例外訊息帶的原文不進紀錄


def test_building_without_redactor_is_refused() -> None:
    config = make_config({}, FakeModel(), redactor=None)
    with pytest.raises(ValueError, match="Redactor"):
        build_inner_graph(config, InMemoryDocStore())


async def test_store_never_falls_back_to_original() -> None:
    store = InMemoryDocStore()
    await store.put_collection(meeting_collection("m1", 3))
    with pytest.raises(NotRedactedError):
        await store.redacted("m1")


async def test_model_only_sees_redacted_text() -> None:
    seen: list[str] = []

    class Spy(FakeModel):
        async def ainvoke(self, input, config=None, **kwargs):  # type: ignore[no-untyped-def]
            seen.append(input[-1].content)
            return await super().ainvoke(input, config)

    model = Spy()
    await build_inner_graph(make_config({"m1": meeting_collection("m1")}, model, redactor=MaskDigits()),
                            InMemoryDocStore()).ainvoke({"source": "m1"})

    assert seen
    assert not any("5550" in text for text in seen)


POOL = PoolExampleSelector((Example(id="e-a", collection_id="other-a", source="別的會議，分機 55501234",
                                    summary="摘要，分機 55509876"),))


async def test_examples_are_redacted_before_reaching_the_model() -> None:
    seen: list[str] = []

    class Spy(FakeModel):
        async def ainvoke(self, input, config=None, **kwargs):  # type: ignore[no-untyped-def]
            seen.append(input[-1].content)
            return await super().ainvoke(input, config)

    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, Spy(), example_selector=POOL, examples_k=1)
    await build_inner_graph(config, store).ainvoke({"source": "m1"})

    assert any("別的會議" in text for text in seen)          # 範例確實送了
    assert not any("5550" in text for text in seen)
    assert "5550" not in (await store.examples("m1"))[0].source


class FailsOnExamples:
    """項目遮得過、範例遮不過。"""

    def redact(self, item: Item) -> Item:
        if item.id.startswith("e-"):
            raise RuntimeError(item.text)
        return MaskDigits().redact(item)


async def test_example_redaction_failure_fails_collection_without_model_calls() -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, model, redactor=FailsOnExamples(),
                         example_selector=POOL, examples_k=1)
    state = await build_inner_graph(config, store).ainvoke({"source": "m1"})

    assert state["status"] == "fail"
    result = await store.result("m1")
    assert result is not None and result.verdict is Verdict.FAIL
    assert result.error == "範例遮蔽失敗：RuntimeError"
    assert model.total == 0
