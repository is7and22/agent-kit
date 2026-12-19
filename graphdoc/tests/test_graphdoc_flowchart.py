"""流程圖段：節點標籤與路由判斷的宣告、菱形分支、跳脫、既有設定不受影響。

帶標籤的 golden 是 `golden/sample_agent_labeled.*`，改了產生器或範例要重產：

    PYTHONPATH=graphdoc/tests uv run python -m dev.graphdoc \\
        --project graphdoc_sample.project:LABELED --out graphdoc/tests/golden
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from langgraph.graph import END, START, StateGraph

from dev.chat.state import ChatState
from dev.contracts.node_io import route_labels
from dev.graphdoc import cli
from dev.graphdoc.check import check_files, generate, undeclared_errors
from dev.graphdoc.facts import default_paths
from dev.graphdoc.flowchart import mermaid_text
from dev.graphdoc.labels import parse_labels
from graphdoc_sample.project import LABELED, PROJECT

GOLDEN = Path(__file__).parent / "golden"
SAMPLE = Path(__file__).parent / "graphdoc_sample"


def _section(md: str) -> str:
    start = md.index("## 流程圖")
    return md[start:md.index("## 附錄", start)]


def _labeled_copy(tmp_path: Path, labels: str) -> Any:
    """帶標籤範例的設定複製到 tmp，標籤檔換成 `labels`。slug 不變，可以拿 golden 比。"""
    shutil.copytree(SAMPLE / "labeled", tmp_path / "labeled")
    (tmp_path / "labeled" / "node_labels.toml").write_text(labels, encoding="utf-8")
    return dataclasses.replace(LABELED, config_path=tmp_path / "labeled" / "graphdoc.toml")


def test_labeled_golden_matches_byte_for_byte() -> None:
    assert cli.run(["--project", "graphdoc_sample.project:LABELED", "--out", str(GOLDEN), "--check"]) == 0


def test_flowchart_uses_labels_and_diamonds() -> None:
    section = _section((GOLDEN / "sample_agent_labeled.md").read_text(encoding="utf-8"))
    assert '["N1 收集欄位"]' in section          # domain 前置代號
    assert '["request:ask_missing"]' in section   # 沒宣告照舊用 id
    assert '{"欄位齊了嗎？"}' in section          # 條件邊是菱形，裡面寫宣告的判斷
    assert '{"route_after_flow"}' in section      # 沒宣告判斷照舊用路由函式名
    assert "未宣告判斷的路由函式：`route_after_flow`" in section
    assert '-->|"欄位齊了"|' in section           # 分支線上是 @route_labels 的宣告
    assert "未宣告標籤的節點：`request:ask_missing`" in section
    for bad in ("classDef", "&nbsp;", "-.->", ":::"):
        assert bad not in section, f"流程圖段不該有 {bad}"


def test_labels_change_turns_check_red(tmp_path: Path) -> None:
    original = (SAMPLE / "labeled" / "node_labels.toml").read_text(encoding="utf-8")
    project = _labeled_copy(tmp_path, original.replace("收集欄位", "改過的名字"))
    md, json_text, facts = generate(project)
    errors = check_files(*default_paths(GOLDEN, project.slug), md, json_text, facts)
    assert any("sample_agent_labeled.md" in e for e in errors)
    assert any("sample_agent_labeled.facts.json" in e for e in errors)


@pytest.mark.parametrize(("labels", "bogus"), [
    ('[nodes."request:no_such_node"]\nlabel = "假"\n', "request:no_such_node"),
    ('[routes.no_such_route]\nlabel = "假"\n', "no_such_route"),
])
def test_unknown_id_or_route_fails_with_the_name(tmp_path: Path, labels: str, bogus: str) -> None:
    """宣告了圖上沒有的節點 id 或路由函式：命令列結束碼非零，stderr 指出是哪一個。"""
    shutil.copytree(SAMPLE / "labeled", tmp_path / "labeled")
    (tmp_path / "labeled" / "node_labels.toml").write_text(labels, encoding="utf-8")
    (tmp_path / "tmp_project.py").write_text(
        "import dataclasses\nfrom pathlib import Path\nfrom graphdoc_sample.project import LABELED\n"
        "PROJECT = dataclasses.replace(LABELED, config_path=Path(__file__).parent / 'labeled' / 'graphdoc.toml')\n",
        encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), str(SAMPLE.parent)])}
    result = subprocess.run(
        [sys.executable, "-m", "dev.graphdoc", "--project", "tmp_project:PROJECT", "--out", str(tmp_path / "out")],
        capture_output=True, text=True, env=env, check=False)
    assert result.returncode != 0
    assert bogus in result.stderr


def test_require_declared_counts_labels_only_when_configured() -> None:
    _, _, labeled = generate(LABELED)
    errors = undeclared_errors(labeled)
    assert "節點標籤未宣告（node_labels.toml 沒有這一節）：request:ask_missing" in errors
    assert "路由判斷未宣告（node_labels.toml 沒有 [routes.route_after_flow]）：route_after_flow" in errors
    _, _, plain = generate(PROJECT)
    assert not any("節點標籤" in e or "路由判斷" in e for e in undeclared_errors(plain))


#: v0.6.0 之後加的段落與欄位。逐一列名，不用萬用比對：以後再加東西，這條要紅，由人決定
_ADDED_SECTIONS = ("## 一句話", "## 脈絡", "## 階段", "## 各階段的節點", "## 檢查點")
#: 檢查點分成結構與印證兩欄後改寫的段落：兩邊都拿掉再比
_REWRITTEN_SECTION = "## 三、節點 × 檢查點"
_ADDED_CHECKPOINT_FACTS = ("items", "rules", "conflicts")
_ADDED_FACTS = ("context", "pattern", "stages", "kind_conflicts")
_ADDED_NODE_FACTS = ("kind", "kind_source", "prompts")


def _without_added_sections(md: str) -> str:
    """拿掉 `_ADDED_SECTIONS` 與 `_REWRITTEN_SECTION` 各段（到下一個二級標題為止）。"""
    kept: list[str] = []
    skipping = False
    for line in md.splitlines(keepends=True):
        if line.startswith("## "):
            skipping = line.rstrip("\n") in (*_ADDED_SECTIONS, _REWRITTEN_SECTION)
        if not skipping:
            kept.append(line)
    return "".join(kept)


def test_config_without_node_labels_matches_v060_outside_new_section() -> None:
    """既有設定（沒有 node_labels）升級後，新增的段落與欄位以外與 v0.6.0 逐位元相同。"""
    md, json_text, _ = generate(PROJECT)
    legacy = GOLDEN / "v0.6.0"
    section = _section(md)
    headings = [line for line in md.splitlines() if line.startswith("## ")]
    assert tuple(headings[:6]) == (*_ADDED_SECTIONS, "## 一、人工宣告來源")   # 由粗到細，既有段落在後
    assert _without_added_sections(md).replace(section, "") == _without_added_sections(
        (legacy / "sample_agent.md").read_text(encoding="utf-8"))
    facts = json.loads(json_text)
    assert facts.pop("flowchart")["labels_file"] is None
    for key in _ADDED_FACTS:
        facts.pop(key)
    for node in facts["nodes"]:
        for key in _ADDED_NODE_FACTS:
            node.pop(key)
        for cell in node["cells"].values():
            cell.pop("structure")
    for key in _ADDED_CHECKPOINT_FACTS:
        facts["checkpoints"].pop(key)
    assert facts == json.loads((legacy / "sample_agent.facts.json").read_text(encoding="utf-8"))


def _two_branch_agent() -> Any:
    @route_labels({"a": "走 A"})
    def route_one(state: ChatState) -> str:
        return "a"

    def route_two(state: ChatState) -> str:
        return "x"

    async def step(state: ChatState) -> dict:
        return {}

    builder = StateGraph(ChatState)
    for name in ("src", "a", "b", "x"):
        builder.add_node(name, step)
    builder.add_edge(START, "src")
    builder.add_conditional_edges("src", route_one, {"a": "a", "b": "b"})
    builder.add_conditional_edges("src", route_two, {"x": "x", "done": END})
    for name in ("a", "b", "x"):
        builder.add_edge(name, END)
    return builder.compile()


def test_two_branch_groups_on_one_node_are_two_diamonds() -> None:
    project = dataclasses.replace(PROJECT, slug="two", build_agent=_two_branch_agent, tools=lambda: [],
                                  sections=())
    section = _section(generate(project)[0])
    assert section.count('{"route_one"}') == 1 and section.count('{"route_two"}') == 1
    assert '-->|"走 A"|' in section       # 有 @route_labels 用宣告
    assert '-->|"done"|' in section       # 沒宣告用鍵
    assert '-->|"x"|' not in section      # 鍵等於目標名時省略


def test_mermaid_text_escapes_what_breaks_the_chart() -> None:
    assert mermaid_text('引號"<b>&#1|`') == "引號#quot;#lt;b#gt;#amp;#35;1#124;#96;"
    assert mermaid_text("一\r\n二\n三") == "一<br/>二<br/>三"


@pytest.mark.parametrize(("data", "match"), [
    ({"nodes": {"a": {}}}, "label"),
    ({"nodes": {"a": {"label": " "}}}, "label"),
    ({"nodes": {"a": {"label": "x", "color": "red"}}}, "color"),
    ({"nodes": {"a": {"label": "x", "domain": ""}}}, "domain"),
    ({"edges": {}}, "edges"),
    ({"routes": {"r": {}}}, "label"),
    ({"routes": {"r": {"label": "x", "domain": "N1"}}}, "domain"),
])
def test_labels_file_shape_errors(data: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_labels(data, "node_labels.toml")
