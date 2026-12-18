"""遮蔽失敗不得送原文：丟例外與回空字串都要讓模型呼叫次數是 0、集合標 fail。"""
from __future__ import annotations

import pytest
from docflow_fixtures import EmptyRedactor, FakeModel, MaskDigits, RaisingRedactor, make_config, meeting_collection

from dev.docflow import InMemoryDocStore, Verdict, build_inner_graph
from dev.docflow.store import NotRedactedError


@pytest.mark.parametrize("redactor", [RaisingRedactor(), EmptyRedactor()], ids=["raises", "empty"])
async def test_redaction_failure_stops_collection_without_model_calls(redactor: object) -> None:
    model = FakeModel()
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, model, redactor=redactor)

    state = await build_inner_graph(config, store).ainvoke({"source": "m1"})

    assert model.total == 0
    assert state["status"] == "fail"
    result = store.result("m1")
    assert result is not None and result.verdict is Verdict.FAIL and result.output_id is None
    assert "遮蔽失敗" in result.error
    assert "第 1 項待辦" not in result.error      # 例外訊息帶的原文不進紀錄


def test_building_without_redactor_is_refused() -> None:
    config = make_config({}, FakeModel(), redactor=None)
    with pytest.raises(ValueError, match="Redactor"):
        build_inner_graph(config, InMemoryDocStore())


def test_store_never_falls_back_to_original() -> None:
    store = InMemoryDocStore()
    store.put_collection(meeting_collection("m1", 3))
    with pytest.raises(NotRedactedError):
        store.redacted("m1")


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
