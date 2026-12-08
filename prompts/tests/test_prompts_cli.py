"""命令列：check、accept、eval 與鎖檔（驗收 2、3、4 的 check 部分）。"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from dev.prompts import STATUS_FAILED, STATUS_PASSED, STATUS_UNEVALUATED, load_prompt, parse_lock
from dev.prompts.cli import DENY_MESSAGE, main


def _lock(root: Path) -> dict:
    return json.loads((root / "prompts.lock.json").read_text(encoding="utf-8"))["prompts"]


def _edit_prompt(root: Path) -> None:
    path = root / "prompts" / "demo.system.prompt"
    path.write_text(path.read_text(encoding="utf-8").replace("假的", "改過的假"), encoding="utf-8")


def test_check_green_when_lock_matches(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 0
    assert "一致（1 支）" in capsys.readouterr().out


def test_check_red_lists_prompt_and_both_commands(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_prompt(project)
    assert main(["check"]) == 1
    err = capsys.readouterr().err
    assert "demo.system：檔案" in err
    assert "dev-prompts eval demo.system" in err
    assert "dev-prompts accept demo.system" in err
    assert "鎖檔提交再推" in err


def test_check_red_when_lock_fingerprint_is_hand_edited(project: Path) -> None:
    """驗收 4 後半：提示詞沒變、鎖檔被手改指紋。"""
    data = json.loads((project / "prompts.lock.json").read_text(encoding="utf-8"))
    data["prompts"]["demo.system"]["sha"] = "0000000000000000"
    (project / "prompts.lock.json").write_text(json.dumps(data), encoding="utf-8")
    assert main(["check"]) == 1


def test_check_red_for_new_prompt_and_for_deleted_prompt(project: Path) -> None:
    (project / "prompts" / "demo.new.prompt").write_text("新的假提示詞", encoding="utf-8")
    assert main(["check"]) == 1
    assert main(["accept", "demo.new"]) == 0
    assert main(["check"]) == 0
    (project / "prompts" / "demo.new.prompt").unlink()
    assert main(["check"]) == 1
    assert main(["accept", "demo.new"]) == 0      # 檔案沒了：從鎖檔移除
    assert "demo.new" not in _lock(project)
    assert main(["check"]) == 0


def test_check_is_read_only(project: Path) -> None:
    before = (project / "prompts.lock.json").read_bytes()
    _edit_prompt(project)
    main(["check"])
    assert (project / "prompts.lock.json").read_bytes() == before


def test_accept_writes_unevaluated(project: Path) -> None:
    _edit_prompt(project)
    assert main(["accept", "demo.system"]) == 0
    entry = _lock(project)["demo.system"]
    assert entry["status"] == STATUS_UNEVALUATED
    assert entry["sha"] == load_prompt("demo.system", project / "prompts").sha
    assert entry["approved_by"] is None
    assert main(["check"]) == 0


def test_accept_denied_by_env_leaves_lock_unchanged(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """驗收 2：DEV_PROMPTS_ACCEPT=deny 下拒絕，鎖檔一個位元都不動；加 --approved-by 放行。"""
    _edit_prompt(project)
    before = (project / "prompts.lock.json").read_bytes()
    monkeypatch.setenv("DEV_PROMPTS_ACCEPT", "deny")
    assert main(["accept", "demo.system"]) == 1
    assert DENY_MESSAGE in capsys.readouterr().err
    assert (project / "prompts.lock.json").read_bytes() == before

    approval = "使用者（假）：「可以，直接更新」"
    assert main(["accept", "demo.system", "--approved-by", approval]) == 0
    entry = _lock(project)["demo.system"]
    assert entry["approved_by"] == approval
    assert entry["status"] == STATUS_UNEVALUATED
    assert main(["check"]) == 0


def test_accept_denied_with_blank_approval(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_PROMPTS_ACCEPT", "deny")
    _edit_prompt(project)
    assert main(["accept", "demo.system", "--approved-by", "  "]) == 1


def _fake_eval(code: int, result: dict | None = None) -> str:
    """假評估指令：可選寫結果檔，再以 `code` 結束。不呼叫任何模型。"""
    write = ""
    if result is not None:
        write = f"open(os.environ['DEV_PROMPTS_RESULT'], 'w').write(json.dumps({result!r}));"
    body = f"import os,sys,json;{write}sys.exit({code})"
    return f'{sys.executable} -c "{body}"'


@pytest.mark.parametrize(("code", "status", "exit_code"), [(0, STATUS_PASSED, 0), (1, STATUS_FAILED, 1)])
def test_eval_records_status_and_run_tag(
    make_project: Callable[..., Path], code: int, status: str, exit_code: int
) -> None:
    """驗收 3：結束碼 0 記評估過、1 記評估不過，都寫進 run tag；評估不過照樣寫鎖檔。"""
    root = make_project({"demo.system": _fake_eval(code)})
    _edit_prompt(root)
    assert main(["eval", "demo.system"]) == exit_code
    entry = _lock(root)["demo.system"]
    sha = load_prompt("demo.system", root / "prompts").sha
    assert entry["status"] == status
    assert entry["sha"] == sha
    assert entry["run_tag"].startswith("demo.system_") and entry["run_tag"].endswith(f"_p{sha}")
    assert main(["check"]) == 0        # 評估不過也一致：提交不擋，由人決定


def test_eval_takes_counts_and_run_tag_from_result_file(make_project: Callable[..., Path]) -> None:
    root = make_project({"demo.system": _fake_eval(0, {"passed": 18, "total": 20, "run_tag": "fake-tag"})})
    assert main(["eval", "demo.system"]) == 0
    entry = parse_lock((root / "prompts.lock.json").read_text(encoding="utf-8"))["demo.system"]
    assert (entry.passed, entry.total, entry.run_tag) == (18, 20, "fake-tag")


def test_eval_passes_prompt_fingerprint_to_command(make_project: Callable[..., Path]) -> None:
    body = ("import os,json;open(os.environ['DEV_PROMPTS_RESULT'],'w').write(json.dumps("
            "{'run_tag': os.environ['DEV_PROMPTS_NAME'] + '@' + os.environ['DEV_PROMPTS_SHA']}))")
    root = make_project({"demo.system": f'{sys.executable} -c "{body}"'})
    assert main(["eval", "demo.system"]) == 0
    sha = load_prompt("demo.system", root / "prompts").sha
    assert _lock(root)["demo.system"]["run_tag"] == f"demo.system@{sha}"


def test_eval_without_registered_command(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["eval", "demo.system"]) == 2
    assert "沒有登記 demo.system" in capsys.readouterr().err


def test_pre_push_skips_other_branches(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _edit_prompt(project)
    monkeypatch.setenv("PRE_COMMIT_REMOTE_BRANCH", "refs/heads/feature")
    assert main(["check", "--pre-push"]) == 0
    assert "不檢查" in capsys.readouterr().out


def test_pre_push_without_env_checks_anyway(project: Path) -> None:
    """不是經 pre-commit 觸發時不知道推去哪，照推主幹檢查（寧可多擋）。"""
    _edit_prompt(project)
    assert main(["check", "--pre-push"]) == 1


def test_broken_lock_is_an_error_not_empty(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (project / "prompts.lock.json").write_text("{壞掉", encoding="utf-8")
    assert main(["check"]) == 2
    assert "不是合法 JSON" in capsys.readouterr().err


def test_lock_is_stable_text(project: Path) -> None:
    text = (project / "prompts.lock.json").read_text(encoding="utf-8")
    assert text.endswith("\n")
    assert list(json.loads(text)) == ["prompts", "version"]


def test_config_in_subdirectory_checks_git_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """設定檔不在 git 根目錄：比對某個 commit 時路徑前綴只加一次；--config 可接在子命令後。"""
    import subprocess

    monkeypatch.delenv("DEV_PROMPTS_ACCEPT", raising=False)
    sub = tmp_path / "proj"
    (sub / "prompts").mkdir(parents=True)
    (sub / "dev-prompts.toml").write_text('directories = ["prompts"]\n', encoding="utf-8")
    (sub / "prompts" / "a.prompt").write_text("假的提示詞\n", encoding="utf-8")
    config = str(sub / "dev-prompts.toml")
    assert main(["accept", "a", "--config", config]) == 0

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("-c", "user.email=fake@example.invalid", "-c", "user.name=fake", "add", "-A")
    git("-c", "user.email=fake@example.invalid", "-c", "user.name=fake", "commit", "-q", "-m", "init")
    monkeypatch.chdir(sub)
    assert main(["check", "--ref", "HEAD", "--config", config]) == 0
    monkeypatch.setenv("PRE_COMMIT_REMOTE_BRANCH", "refs/heads/main")
    assert main(["check", "--pre-push", "--config", config]) == 0     # 沒有 TO_REF 時比 HEAD

    (sub / "prompts" / "a.prompt").write_text("改過的假提示詞\n", encoding="utf-8")
    git("-c", "user.email=fake@example.invalid", "-c", "user.name=fake",
        "commit", "-q", "-am", "改提示詞")
    assert main(["accept", "a", "--config", config]) == 0              # 鎖檔寫了沒提交
    assert main(["check", "--config", config]) == 0                    # 工作目錄一致
    assert main(["check", "--pre-push", "--config", config]) == 1      # 要推的 HEAD 是舊鎖檔


def test_bom_does_not_hide_frontmatter_or_change_fingerprint(project: Path) -> None:
    path = project / "prompts" / "demo.system.prompt"
    text = path.read_text(encoding="utf-8")
    path.write_text("﻿" + text, encoding="utf-8")
    prompt = load_prompt("demo.system", project / "prompts")
    assert prompt.model == "fake-model"
    assert main(["check"]) == 0


def test_eval_command_not_found(make_project: Callable[..., Path], capsys: pytest.CaptureFixture[str]) -> None:
    root = make_project({"demo.system": "no-such-command-for-dev-prompts-test"})
    before = (root / "prompts.lock.json").read_bytes()
    assert main(["eval", "demo.system"]) == 2
    assert "跑不起來" in capsys.readouterr().err
    assert (root / "prompts.lock.json").read_bytes() == before
