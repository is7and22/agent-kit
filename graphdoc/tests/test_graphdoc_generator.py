"""產生器驗收：golden file、未宣告、不變量回歸、prompt 指紋、擴充段落。

範例 agent 在 `graphdoc_sample/`；golden file 在 `golden/`。改了產生器或範例要重產：

    PYTHONPATH=graphdoc/tests uv run python -m dev.graphdoc \\
        --project graphdoc_sample.project:PROJECT --out graphdoc/tests/golden
"""
from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from dev.graphdoc import cli
from dev.graphdoc.check import check_files, generate, undeclared_errors
from dev.graphdoc.facts import default_paths
from dev.graphdoc.text import UNDECIDABLE, UNDECLARED
from graphdoc_sample import agent as sample_agent
from graphdoc_sample.agent import Variant
from graphdoc_sample.project import make_project

GOLDEN = Path(__file__).parent / "golden"
PROJECT_REF = "graphdoc_sample.project:PROJECT"


def _check(project, out: Path) -> list[str]:
    md, json_text, facts = generate(project)
    return check_files(*default_paths(out, project.slug), md, json_text, facts)


def test_golden_file_matches_byte_for_byte() -> None:
    assert cli.run(["--project", PROJECT_REF, "--out", str(GOLDEN), "--check"]) == 0


def test_changing_one_node_io_turns_check_red() -> None:
    errors = _check(make_project(Variant(collect_summary="改過的說明")), GOLDEN)
    assert any("sample_agent.md" in e for e in errors)
    assert any("sample_agent.facts.json" in e for e in errors)


def test_extension_section_is_in_check() -> None:
    project = make_project()
    section = project.sections[0]
    changed = dataclasses.replace(section, collect=lambda agent: {"flows": 99})
    errors = _check(dataclasses.replace(project, sections=(changed,)), GOLDEN)
    assert errors, "擴充段落改了，--check 應該紅"


def test_undeclared_node_cell_and_require_declared() -> None:
    _, _, facts = generate(make_project(Variant(drop_confirm_decl=True)))
    confirm = next(n for n in facts["nodes"] if n["id"] == "request:confirm")
    assert not confirm["declared"]
    assert facts["undeclared"]["nodes"] == ["request:confirm"]
    md, _, _ = generate(make_project(Variant(drop_confirm_decl=True)))
    row = next(line for line in md.splitlines() if line.startswith("| `request:confirm`"))
    assert UNDECLARED in row
    assert undeclared_errors(facts)

    _, _, full = generate(make_project())
    assert undeclared_errors(full) == []


def test_require_declared_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import graphdoc_sample.project as sample_project

    assert cli.run(["--project", PROJECT_REF, "--out", str(tmp_path), "--require-declared"]) == 0
    monkeypatch.setattr(sample_project, "PROJECT", make_project(Variant(drop_confirm_decl=True)))
    assert cli.run(["--project", PROJECT_REF, "--out", str(tmp_path), "--require-declared"]) == 1


def test_undecidable_is_not_undeclared() -> None:
    """無法判定的格子（interrupt、只宣告 GUARDRAILS）不會讓 --require-declared 擋。"""
    _, _, facts = generate(make_project())
    states = [c["state"] for n in facts["nodes"] for c in n["cells"].values()]
    assert UNDECIDABLE in states
    assert undeclared_errors(facts) == []


def test_invariant_regression_turns_check_red(tmp_path: Path) -> None:
    """上次 PASS、這次 VIOLATED → --check 紅，而且訊息指出是回歸。"""
    for name in ("sample_agent.md", "sample_agent.facts.json"):
        shutil.copy(GOLDEN / name, tmp_path / name)
    previous = json.loads((tmp_path / "sample_agent.facts.json").read_text(encoding="utf-8"))
    assert {r["id"]: r["status"] for r in previous["invariants"]}["write-tools-idempotent"] == "PASS"

    errors = _check(make_project(Variant(submit_idempotent=False)), tmp_path)
    assert "不變量回歸：write-tools-idempotent 上次 PASS，這次 VIOLATED" in errors


def test_violated_without_previous_pass_is_not_regression(tmp_path: Path) -> None:
    """VIOLATED 本身不是回歸：先以 VIOLATED 版產出，再 --check 同一版，綠。"""
    project = make_project(Variant(submit_idempotent=False))
    md, json_text, facts = generate(project)
    md_path, json_path = default_paths(tmp_path, project.slug)
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json_text, encoding="utf-8")
    assert check_files(md_path, json_path, md, json_text, facts) == []


def test_prompt_change_changes_fingerprint_and_hides_text(monkeypatch: pytest.MonkeyPatch) -> None:
    md, _, facts = generate(make_project())
    before = facts["prompts"][0]["sha256"]
    assert sample_agent.SAMPLE_PROMPT.splitlines()[0] not in md

    monkeypatch.setattr(sample_agent, "SAMPLE_PROMPT", "改過的假 prompt")
    md2, _, facts2 = generate(make_project())
    assert facts2["prompts"][0]["sha256"] != before
    assert "改過的假 prompt" not in md2
    assert _check(make_project(), GOLDEN)


def test_non_node_checkpoints_are_never_hardcoded() -> None:
    """非節點層級的檢查點只來自設定檔：沒宣告就不會出現在「有做」那張表。"""
    _, _, facts = generate(make_project())
    listed = {c["checkpoint"] for c in facts["checkpoints"]["non_node"]}
    assert listed == {"state_management", "short_term_memory", "evaluation", "observability"}


def test_facts_json_keys_are_sorted() -> None:
    text = (GOLDEN / "sample_agent.facts.json").read_text(encoding="utf-8")
    assert text == json.dumps(json.loads(text), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
