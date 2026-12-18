"""節點標籤的 group：facts 的區清單、`--check` 擋漏寫、不寫 group 的檔輸出不變。

範例的區名與節點名都是假的。不寫 group 的既有標籤檔逐字不變，由
`test_graphdoc_flowchart.py` 的 golden 比對（`sample_agent_labeled.*`）守。
"""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from dev.graphdoc.check import generate, group_errors
from dev.graphdoc.labels import parse_labels
from graphdoc_sample.project import LABELED

SAMPLE = Path(__file__).parent / "graphdoc_sample"

#: 終端色碼；CI 上 loguru 會替 log 行上色，比對前先去掉
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

#: 範例圖的每個節點都寫了 group；區的第一次出現順序是「乙區、甲區、丙區」，刻意不照字母
GROUPED = """\
[nodes.intercept_turn]
label = "攔截檢查"
group = "乙區"

[nodes.intercept_reply]
label = "攔截回覆"
group = "乙區"

[nodes.request]
label = "申請流程"
group = "甲區"

[nodes."request:collect"]
label = "收集欄位"
domain = "N1"
group = "甲區"

[nodes."request:ask_missing"]
label = "追問"
group = "甲區"

[nodes.classify_intent]
label = "判斷意圖"
group = "乙區"

[nodes."request:confirm"]
label = "確認"
group = "甲區"

[nodes."request:submit"]
label = "送出"
group = "甲區"

[nodes.chat]
label = "閒聊"
group = "丙區"

[nodes."chat:reply"]
label = "固定回覆"
group = "丙區"

[nodes.confirm_client_tool_calls]
label = "確認寫入動作"
group = "乙區"
"""


def _write_project(tmp_path: Path, labels: str) -> Path:
    """帶標籤範例複製到 tmp、標籤檔換成 `labels`，回傳可給命令列用的 PYTHONPATH 根。"""
    shutil.copytree(SAMPLE / "labeled", tmp_path / "labeled")
    (tmp_path / "labeled" / "node_labels.toml").write_text(labels, encoding="utf-8")
    (tmp_path / "tmp_project.py").write_text(
        "import dataclasses\nfrom pathlib import Path\nfrom graphdoc_sample.project import LABELED\n"
        "PROJECT = dataclasses.replace(LABELED, config_path=Path(__file__).parent / 'labeled' / 'graphdoc.toml')\n",
        encoding="utf-8")
    return tmp_path


def _project(tmp_path: Path, labels: str) -> Any:
    _write_project(tmp_path, labels)
    return dataclasses.replace(LABELED, config_path=tmp_path / "labeled" / "graphdoc.toml")


def _cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(root), str(SAMPLE.parent)])}
    return subprocess.run(
        [sys.executable, "-m", "dev.graphdoc", "--project", "tmp_project:PROJECT",
         "--out", str(root / "out"), *args],
        capture_output=True, text=True, env=env, check=False)


def test_groups_follow_label_file_sequence(tmp_path: Path) -> None:
    md, _, facts = generate(_project(tmp_path, GROUPED))
    flow = facts["flowchart"]
    assert flow["labels"]["request:collect"] == {"label": "收集欄位", "domain": "N1", "group": "甲區"}
    assert flow["groups"] == [
        {"name": "乙區", "nodes": ["intercept_turn", "intercept_reply", "classify_intent",
                                  "confirm_client_tool_calls"]},
        {"name": "甲區", "nodes": ["request", "request:collect", "request:ask_missing",
                                  "request:confirm", "request:submit"]},
        {"name": "丙區", "nodes": ["chat", "chat:reply"]},
    ]
    assert flow["ungrouped"] == []
    assert group_errors(facts) == []
    assert "### 節點與區" in md
    assert "| `request:collect` | N1 收集欄位 | 甲區 |" in md


def test_missing_group_turns_check_red_and_names_the_node(tmp_path: Path) -> None:
    partial = GROUPED.replace('label = "追問"\ngroup = "甲區"\n', 'label = "追問"\n')
    root = _write_project(tmp_path, partial)
    assert _cli(root).returncode == 0              # 不帶旗標照舊產出
    result = _cli(root, "--check")
    assert result.returncode == 1
    plain = _ANSI.sub("", result.stderr)
    errors = [line for line in plain.splitlines() if " | INFO " not in line]   # 去掉 log 行
    assert errors == [
        "節點沒有寫區（node_labels.toml 有節點寫了 group，每個圖節點都要寫）：request:ask_missing"]
    _, _, facts = generate(_project(tmp_path / "again", partial))
    assert facts["flowchart"]["labels"]["request:ask_missing"]["group"] is None
    assert "request:ask_missing" not in [n for g in facts["flowchart"]["groups"] for n in g["nodes"]]


def test_node_without_label_section_counts_as_ungrouped(tmp_path: Path) -> None:
    """標籤檔整節沒寫的圖節點也算漏寫：畫面一樣少一個框。"""
    without = GROUPED.replace('[nodes.chat]\nlabel = "閒聊"\ngroup = "丙區"\n', "")
    _, _, facts = generate(_project(tmp_path, without))
    assert facts["flowchart"]["ungrouped"] == ["chat"]
    assert len(group_errors(facts)) == 1


def test_label_file_without_group_has_no_group_keys() -> None:
    _, _, facts = generate(LABELED)
    flow = facts["flowchart"]
    assert "groups" not in flow and "ungrouped" not in flow
    assert all("group" not in entry for entry in flow["labels"].values())
    assert group_errors(facts) == []


@pytest.mark.parametrize(("data", "match"), [
    ({"routes": {"r": {"label": "假", "group": "甲區"}}}, "不認得的欄位"),
    ({"nodes": {"n": {"label": "假", "group": ""}}}, "group 必須是非空字串"),
    ({"nodes": {"n": {"label": "假", "group": 1}}}, "group 必須是非空字串"),
])
def test_group_field_shape_errors(data: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_labels(data, "node_labels.toml")
