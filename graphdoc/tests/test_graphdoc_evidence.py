"""檢查點「做對沒有」：從測試與評估的結果檔算，不讀宣告、比對 commit。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from dev.graphdoc import evidence_cli
from dev.graphdoc.evidence import git_commit, read_eval, read_junit, same_commit

FACTS = Path(__file__).parent / "golden" / "sample_agent.facts.json"
OLD, NOW = "a" * 40, "b" * 40


def _case(name: str, claim: str, inner: str = "", commit: str | None = NOW) -> str:
    props = f'<property name="graphdoc.checkpoint" value="{claim}"/>'
    if commit:
        props += f'<property name="graphdoc.commit" value="{commit}"/>'
    return f'<testcase classname="t" name="{name}"><properties>{props}</properties>{inner}</testcase>'


def _junit(path: Path, *cases: str, at: str = "2026-01-02T03:04:05+00:00") -> Path:
    path.write_text(f'<testsuites><testsuite timestamp="{at}">{"".join(cases)}</testsuite></testsuites>',
                    encoding="utf-8")
    return path


def _eval(path: Path, *rows: dict[str, Any], commit: str = NOW, at: str = "2026-01-02T00:00:00+00:00") -> Path:
    path.write_text(json.dumps({"run_at": at, "commit": commit, "cases_file": f"{path.stem}.cases.json",
                                "results": [{"assertions": 1, **r} for r in rows]}),
                    encoding="utf-8")
    return path


def _run(tmp_path: Path, *args: str, facts: Path = FACTS, commit: str = NOW) -> tuple[dict[str, Any], str]:
    out = tmp_path / "out"
    assert evidence_cli.run(["--facts", str(facts), "--out", str(out), "--commit", commit, *args]) == 0
    data = json.loads((out / "sample_agent.evidence.json").read_text(encoding="utf-8"))
    return ({i["checkpoint"]: i for i in data["items"]},
            (out / "sample_agent.evidence.md").read_text(encoding="utf-8"))


PASS_AND_FAIL = (_case("ok", "tool_calling;black_box;"), _case("bad", "guardrails;code_check;", "<failure/>"))


def test_passed_failed_and_missing(tmp_path: Path) -> None:
    items, md = _run(tmp_path, "--junit", str(_junit(tmp_path / "r.xml", *PASS_AND_FAIL)))
    assert (items["tool_calling"]["status"], items["tool_calling"]["stale"]) == ("verified", False)
    assert items["tool_calling"]["latest"] == {
        "method": "black_box", "source": "r.xml", "case": "t::ok", "passed": True, "commit": NOW,
        "date": "2026-01-02T03:04:05+00:00", "stale": False,
        "inputs_fingerprint": json.loads(FACTS.read_text(encoding="utf-8"))["inputs_fingerprint"]}
    assert items["guardrails"]["status"] == "failed"
    assert items["state_management"]["status"] == "unverified"   # 結構是綠的，沒有結果就不是已印證
    assert "| 4 狀態管理 | ✅ 有接上 | ⚠️ 沒有印證 |" in md
    table = md.split("## 檢查點", 1)[1]
    assert table.index("| 8 護欄") < table.index("| 4 狀態管理") < table.index("| 3 工具呼叫")


def test_other_commit_is_stale(tmp_path: Path) -> None:
    items, md = _run(tmp_path, "--junit", str(_junit(tmp_path / "r.xml", *PASS_AND_FAIL)), commit=OLD)
    assert (items["tool_calling"]["status"], items["tool_calling"]["stale"]) == ("verified", True)
    assert "⚠️ 已印證，過期" in md and "✅ 已印證" not in md


def test_result_without_commit_is_stale(tmp_path: Path) -> None:
    path = _junit(tmp_path / "r.xml", _case("ok", "tool_calling;black_box;", commit=None))
    assert _run(tmp_path, "--junit", str(path))[0]["tool_calling"]["stale"]


def test_latest_run_of_the_same_case_wins(tmp_path: Path) -> None:
    old = _junit(tmp_path / "old.xml", _case("x", "tool_calling;black_box;", "<failure/>", OLD), at="2026-01-01T00:00:00+00:00")
    new = _junit(tmp_path / "new.xml", _case("x", "tool_calling;black_box;"))
    item = _run(tmp_path, "--junit", str(new), "--junit", str(old))[0]["tool_calling"]
    assert (item["status"], item["stale"], len(item["results"])) == ("verified", False, 1)


def test_same_code_passing_and_failing_is_a_failure(tmp_path: Path) -> None:
    bad = _junit(tmp_path / "a.xml", _case("x", "tool_calling;black_box;", "<failure/>"), at="2026-01-01T00:00:00+00:00")
    good = _junit(tmp_path / "b.xml", _case("x", "tool_calling;black_box;"))
    assert _run(tmp_path, "--junit", str(bad), "--junit", str(good))[0]["tool_calling"]["status"] == "failed"


def test_same_case_id_in_two_eval_sets_are_two_cases(tmp_path: Path) -> None:
    row = {"id": "R-1", "checkpoints": ["hallucination"]}
    bad = _eval(tmp_path / "a.json", {**row, "passed": False}, commit=OLD)
    good = _eval(tmp_path / "b.json", {**row, "passed": True}, at="2026-01-03T00:00:00+00:00")
    item = _run(tmp_path, "--eval", str(bad), "--eval", str(good))[0]["hallucination"]
    assert item["status"] == "failed" and len(item["results"]) == 2


def test_eval_case_without_assertions_proves_nothing(tmp_path: Path) -> None:
    path = _eval(tmp_path / "e.json", {"id": "c", "passed": True, "checkpoints": ["hallucination"], "assertions": 0})
    assert _run(tmp_path, "--eval", str(path))[0]["hallucination"]["status"] == "unverified"


def test_commit_is_dirty_with_new_source_but_not_with_reports(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=/dev/null",
                        *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    git("commit", "--allow-empty", "-m", "x")
    (tmp_path / "junit.xml").write_text("", encoding="utf-8")
    clean = git_commit(tmp_path)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "new.py").write_text("", encoding="utf-8")
    assert clean and git_commit(tmp_path) == f"{clean}-dirty" and not clean.endswith("-dirty")


def test_one_failing_case_outweighs_passing_ones(tmp_path: Path) -> None:
    path = _junit(tmp_path / "r.xml", _case("a", "tool_calling;black_box;"), _case("b", "tool_calling;black_box;", "<error/>"))
    item = _run(tmp_path, "--junit", str(path))[0]["tool_calling"]
    assert item["status"] == "failed" and item["latest"]["case"] == "t::b"


def test_skipped_and_other_agents_do_not_count(tmp_path: Path) -> None:
    path = _junit(tmp_path / "r.xml", _case("a", "tool_calling;black_box;", "<skipped/>"),
                  _case("b", "planning;black_box;someone_else"), _case("c", "hallucination;black_box;sample_agent"))
    items = _run(tmp_path, "--junit", str(path))[0]
    assert [items[c]["status"] for c in ("tool_calling", "planning", "hallucination")] == [
        "unverified", "unverified", "verified"]


def test_eval_cases_count_but_probes_do_not(tmp_path: Path) -> None:
    path = _eval(tmp_path / "e.json",
                 {"id": "c1", "passed": True, "checkpoints": ["hallucination"], "measurement_kind": None},
                 {"id": "c2", "passed": True, "checkpoints": ["planning"], "measurement_kind": "capability_probe"},
                 {"id": "old", "passed": True})
    items, md = _run(tmp_path, "--eval", str(path))
    assert items["hallucination"]["status"] == "verified" and items["planning"]["status"] == "unverified"
    assert "| 評估 | `e.json` | `c1` | 通過 |" in md


def test_unverifiable_shows_its_reason_and_results_win(tmp_path: Path) -> None:
    facts = json.loads(FACTS.read_text(encoding="utf-8"))
    for i in facts["checkpoints"]["items"]:
        if i["checkpoint"] in ("long_term_memory", "tool_calling"):
            i["unverifiable"] = {"category": "physical_deletion", "reason": "刪了看不到"}
    path = tmp_path / "f.json"
    path.write_text(json.dumps(facts), encoding="utf-8")
    items, md = _run(tmp_path, "--junit", str(_junit(tmp_path / "r.xml", *PASS_AND_FAIL)), facts=path)
    assert items["long_term_memory"]["status"] == "unverifiable" and "無法印證（物理刪除：刪了看不到）" in md
    assert items["tool_calling"]["status"] == "verified"


def test_unknown_checkpoint_in_results_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="typo"):
        read_junit(_junit(tmp_path / "r.xml", _case("a", "typo;black_box;")))
    with pytest.raises(ValueError, match="typo"):
        read_eval(_eval(tmp_path / "e.json", {"id": "c", "passed": True, "checkpoints": ["typo"]}))


def test_facts_from_an_older_version_are_rejected(tmp_path: Path) -> None:
    legacy = FACTS.parent / "v0.6.0" / "sample_agent.facts.json"
    with pytest.raises(ValueError, match="重產"):
        _run(tmp_path, facts=legacy)


@pytest.mark.parametrize(("a", "b", "same"), [
    (NOW, NOW, True), (NOW[:8], NOW, True), (NOW[:4], NOW, False), (OLD, NOW, False), (None, NOW, False),
    (NOW + "-dirty", NOW, False), (NOW + "-dirty", NOW + "-dirty", False),
])
def test_same_commit(a: str | None, b: str, same: bool) -> None:
    assert same_commit(a, b) is same


def _pytest(tmp_path: Path, test: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "conftest.py").write_text('pytest_plugins = ["dev.graphdoc.pytest_plugin"]\n', encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_it.py").write_text("import pytest\n\n" + test, encoding="utf-8")
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "--strict-markers", "--junitxml=r.xml",
                           "--graphdoc-commit", NOW], cwd=tmp_path, capture_output=True, text=True)


def test_marker_reaches_the_evidence_file(tmp_path: Path) -> None:
    done = _pytest(tmp_path, '@pytest.mark.checkpoint("tool_calling")\ndef test_a(): pass\n\n'
                             '@pytest.mark.checkpoint("guardrails", method="code_check")\ndef test_b(): assert 0\n')
    assert "1 failed, 1 passed" in done.stdout, done.stdout + done.stderr
    items, _ = _run(tmp_path, "--junit", str(tmp_path / "r.xml"))
    assert (items["tool_calling"]["status"], items["tool_calling"]["stale"]) == ("verified", False)
    assert items["guardrails"]["status"] == "failed"


def test_marker_typo_stops_the_run(tmp_path: Path) -> None:
    done = _pytest(tmp_path, '@pytest.mark.checkpoint("typo")\ndef test_a(): pass\n')
    assert done.returncode != 0 and "不是檢查點 id" in done.stdout + done.stderr
