"""評估模式選範例排除本集合：範例池含本集合時，選出的範例不含它。"""
from __future__ import annotations

from collections.abc import Sequence

import pytest
from docflow_fixtures import FakeModel, make_config, meeting_collection

from dev.docflow import Collection, Example, InMemoryDocStore, PoolExampleSelector, build_inner_graph

POOL = (
    Example(id="e-self", collection_id="m1", source="本集合原文", summary="本集合摘要"),
    Example(id="e-a", collection_id="other-a", source="甲原文", summary="甲摘要"),
    Example(id="e-b", collection_id="other-b", source="乙原文", summary="乙摘要"),
)


class IgnoresExclude:
    """寫錯的實作：不理 exclude。節點要自己擋住。"""

    def select(self, collection: Collection, k: int, exclude: frozenset[str]) -> list[Example]:
        return list(POOL)[:k]


async def _selected(selector: object, *, eval_mode: bool, k: int = 2) -> Sequence[str]:
    store = InMemoryDocStore()
    config = make_config({"m1": meeting_collection("m1")}, FakeModel(), example_selector=selector,
                         examples_k=k, eval_mode=eval_mode)
    state = await build_inner_graph(config, store).ainvoke({"source": "m1"})
    assert [e.id for e in await store.examples("m1")] == state["example_ids"]
    return state["example_ids"]


@pytest.mark.parametrize("selector", [PoolExampleSelector(POOL), IgnoresExclude()], ids=["pool", "ignores-exclude"])
async def test_eval_mode_never_picks_own_collection(selector: object) -> None:
    picked = await _selected(selector, eval_mode=True)
    assert "e-self" not in picked
    assert picked                       # 其他集合的範例照樣選得到


async def test_outside_eval_mode_pool_is_used_as_given() -> None:
    assert await _selected(PoolExampleSelector(POOL), eval_mode=False) == ["e-self", "e-a"]
