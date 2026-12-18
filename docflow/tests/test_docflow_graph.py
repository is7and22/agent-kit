"""圖的形狀：每個部分一個節點且標籤可見、改寫回到規則檢查、state 不放全文、graphdoc 文件與程式一致。"""
from __future__ import annotations

from collections import Counter

import pytest
from docflow_docs import HERE, INNER, LABEL_FILES, OUTER, README, flowchart, inner, outer
from docflow_fixtures import FakeModel, make_config, meeting_collection
from langgraph.checkpoint.memory import InMemorySaver

from dev.contracts.graph import NodeKind
from dev.docflow import Collection, InMemoryDocStore, Part, build_inner_graph, describe, labels_toml
from dev.docflow.graph import StateTooLargeError
from dev.graphdoc import cli

INNER_PARTS = [p for p in Part if p is not Part.EXPERIMENT]


def _tags(graph: object) -> Counter[str]:
    return Counter(n.semantic_tag for n in describe(graph).graph_nodes() if n.kind is not NodeKind.BOUNDARY)


def test_inner_graph_has_each_part_once_and_every_node_tagged() -> None:
    nodes = [n for n in describe(inner()).graph_nodes() if n.kind is not NodeKind.BOUNDARY]
    assert all(n.semantic_tag and n.semantic_tag.startswith("docflow.") for n in nodes), \
        [n.id for n in nodes if not n.semantic_tag]
    tags = _tags(inner())
    assert {p.tag: tags[p.tag] for p in INNER_PARTS} == {p.tag: 1 for p in INNER_PARTS}
    assert tags[Part.EXPERIMENT.tag] == 0


def test_experiment_part_is_in_outer_graph_once() -> None:
    tags = _tags(outer())
    assert tags[Part.EXPERIMENT.tag] == 1
    assert tags["docflow.run"] == 1
    kinds = {n.id: n.kind for n in describe(outer()).graph_nodes()}
    assert kinds["run"] is NodeKind.SUBGRAPH


def test_llm_parts_are_llm_nodes() -> None:
    kinds = {n.semantic_tag: n.kind for n in describe(inner()).graph_nodes()}
    assert {t for t, k in kinds.items() if k is NodeKind.LLM} == {
        Part.SUMMARIZE.tag, Part.COMBINE.tag, Part.EXTRACT.tag, Part.JUDGE.tag, Part.REVISE.tag}


def test_revise_loops_back_to_rule_check_not_summarize() -> None:
    edges = {(e.source, e.target) for e in describe(inner()).graph_edges()}
    assert ("revise", "rule_check") in edges
    assert not any(src == "revise" and dst != "rule_check" for src, dst in edges)


async def test_state_never_holds_long_strings() -> None:
    model = FakeModel(fix_needed=1)
    config = make_config({"m1": meeting_collection("m1", 200)}, model, max_revisions=2)
    graph = build_inner_graph(config, InMemoryDocStore(), checkpointer=InMemorySaver())
    run = {"configurable": {"thread_id": "t"}}
    await graph.ainvoke({"source": "m1"}, run)

    longest = 0
    async for snap in graph.aget_state_history(run):
        stack = [snap.values]
        while stack:
            value = stack.pop()
            if isinstance(value, str):
                longest = max(longest, len(value))
            elif isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    assert 0 < longest <= config.max_state_chars


async def test_node_writing_long_string_to_state_is_refused() -> None:
    long_id = "x" * 600

    class LongIdLoader:
        def load(self, source: str) -> Collection:
            return meeting_collection(long_id, 3)

    config = make_config({}, FakeModel(), loader=LongIdLoader())
    with pytest.raises(StateTooLargeError, match="load.collection_id"):
        await build_inner_graph(config, InMemoryDocStore()).ainvoke({"source": "m1"})


async def test_full_text_as_input_source_is_refused() -> None:
    model = FakeModel()
    config = make_config({}, model)
    with pytest.raises(StateTooLargeError, match="source"):
        await build_inner_graph(config, InMemoryDocStore()).ainvoke({"source": "會議全文" * 200})
    assert model.total == 0


@pytest.mark.parametrize("name", sorted(LABEL_FILES))
def test_label_files_are_generated_from_graph(name: str) -> None:
    assert (HERE / name).read_text(encoding="utf-8") == labels_toml(LABEL_FILES[name]()), \
        "標籤檔與圖不一致：PYTHONPATH=docflow/tests uv run python -m docflow_docs 重產"


@pytest.mark.parametrize("ref", ["docflow_docs:INNER", "docflow_docs:OUTER"])
def test_graphdoc_check_is_green(ref: str) -> None:
    assert cli.run(["--project", ref, "--out", str(HERE), "--check"]) == 0


@pytest.mark.parametrize(("project", "parts"), [(INNER, INNER_PARTS), (OUTER, list(Part))])
def test_graphdoc_flowchart_shows_every_part(project: object, parts: list[Part]) -> None:
    md = (HERE / f"{project.slug}.md").read_text(encoding="utf-8")  # type: ignore[attr-defined]
    chart = md.split("## 流程圖", 1)[1].split("```", 2)[1]
    for part in parts:
        assert chart.count(f'"{part.tag} ') == 1, part.tag


def test_readme_diagram_is_the_generated_one() -> None:
    readme = README.read_text(encoding="utf-8")
    for project in (INNER, OUTER):
        assert f"<!-- graphdoc:{project.slug} -->\n```mermaid{flowchart(project.slug)}```" in readme, \
            f"README 的圖跟 {project.slug}.md 不同：PYTHONPATH=docflow/tests uv run python -m docflow_docs 重產"
