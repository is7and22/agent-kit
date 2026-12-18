"""graphdoc 的專案定義：內層圖、外層圖，以及設了全部路由設定點的內層圖。用的是範例業務（假會議紀錄）的設定。

重產文件（標籤檔先產，graphdoc 讀它，最後把流程圖貼進 README）：

    PYTHONPATH=docflow/tests uv run python -m docflow_docs
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docflow_fixtures import FakeModel, make_config, meeting_collection, routed_overrides

from dev.docflow import InMemoryDocStore, build_experiment_graph, build_inner_graph, labels_toml
from dev.graphdoc import GraphDocProject

HERE = Path(__file__).parent / "graph"
README = Path(__file__).parents[1] / "README.md"


def _config() -> Any:
    return make_config({"m1": meeting_collection("m1", 3)}, FakeModel())


def inner() -> Any:
    return build_inner_graph(_config(), InMemoryDocStore())


def routed() -> Any:
    """四個路由設定點全設：關卡、空集合產出、定稿處理都在圖上。"""
    config = make_config({"m1": meeting_collection("m1", 3)}, FakeModel(), **routed_overrides())
    return build_inner_graph(config, InMemoryDocStore())


def outer() -> Any:
    return build_experiment_graph(_config(), InMemoryDocStore())


INNER = GraphDocProject(slug="docflow_inner", config_path=HERE / "inner.graphdoc.toml", build_agent=inner)
OUTER = GraphDocProject(slug="docflow_experiment", config_path=HERE / "experiment.graphdoc.toml",
                        build_agent=outer)
ROUTED = GraphDocProject(slug="docflow_inner_routed", config_path=HERE / "routed.graphdoc.toml", build_agent=routed)
LABEL_FILES = {"inner.node_labels.toml": inner, "experiment.node_labels.toml": outer,
               "routed.node_labels.toml": routed}


def write_labels() -> None:
    for name, build in LABEL_FILES.items():
        (HERE / name).write_text(labels_toml(build()), encoding="utf-8")


def flowchart(slug: str) -> str:
    """graphdoc 文件裡「流程圖」那段的 mermaid 內容。"""
    md = (HERE / f"{slug}.md").read_text(encoding="utf-8")
    return md.split("## 流程圖", 1)[1].split("```mermaid", 1)[1].split("```", 1)[0]


def paste_into_readme() -> None:
    text = README.read_text(encoding="utf-8")
    for slug in (INNER.slug, OUTER.slug, ROUTED.slug):
        block = re.compile(rf"(<!-- graphdoc:{slug} -->\n```mermaid).*?(```\n<!-- /graphdoc:{slug} -->)", re.S)
        text, n = block.subn(lambda m: m.group(1) + flowchart(slug) + m.group(2), text)
        if n != 1:
            raise LookupError(f"README 找不到 {slug} 的標記")
    README.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    from dev.graphdoc import cli

    write_labels()
    for ref in ("docflow_docs:INNER", "docflow_docs:OUTER", "docflow_docs:ROUTED"):
        cli.run(["--project", ref, "--out", str(HERE)])
    paste_into_readme()
