"""pre-push hook 端到端：真的 git push，經 pre-commit 框架觸發（驗收 1、4）。

hook 定義讀 repo 根目錄的 `.pre-commit-hooks.yaml`（項目引用的就是那一份），只把
`entry` 換成這個 venv 的直譯器：測試環境不一定有 `uv`。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PRE_COMMIT = Path(sys.executable).parent / "pre-commit"
PROMPT = "---\nmodel: fake-model\n---\n你是假的助手，今天是 {{today}}。\n"

pytestmark = pytest.mark.skipif(not PRE_COMMIT.exists(), reason="這個 venv 沒裝 pre-commit")


def _hook_config() -> str:
    hooks = yaml.safe_load((REPO_ROOT / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    hook = next(h for h in hooks if h["id"] == "dev-prompts-check")
    hook["entry"] = f"{sys.executable} -m dev.prompts check --pre-push"
    return yaml.safe_dump({"repos": [{"repo": "local", "hooks": [hook]}]}, allow_unicode=True)


class Repo:
    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.root = root
        self.env = env

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, text=True)
        if check and result.returncode != 0:
            raise AssertionError(f"{args} 失敗：\n{result.stdout}\n{result.stderr}")
        return result

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return self.run("git", *args, check=check)

    def push(self, refspec: str) -> subprocess.CompletedProcess[str]:
        return self.git("push", "origin", refspec, check=False)

    def prompts(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return self.run(sys.executable, "-m", "dev.prompts", *args, check=check)

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def lock(self) -> dict:
        return json.loads((self.root / "prompts.lock.json").read_text(encoding="utf-8"))["prompts"]


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PRE_COMMIT", "DEV_PROMPTS"))}
    env.update(PRE_COMMIT_HOME=str(tmp_path / "pre-commit-home"), GIT_CONFIG_NOSYSTEM="1",
               HOME=str(tmp_path), GIT_TERMINAL_PROMPT="0")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, env=env)
    r = Repo(tmp_path / "work", env)
    r.root.mkdir()
    r.git("init", "-q", "-b", "main")
    r.git("config", "user.email", "fake@example.invalid")
    r.git("config", "user.name", "fake")
    r.git("remote", "add", "origin", str(remote))
    r.write("dev-prompts.toml", 'directories = ["prompts"]\n')
    r.write("prompts/demo.system.prompt", PROMPT)
    r.write("app.py", "VALUE = 1\n")
    r.write(".pre-commit-config.yaml", _hook_config())
    r.prompts("accept", "demo.system")
    r.git("add", "-A")
    r.git("commit", "-q", "-m", "init")
    r.git("push", "-q", "origin", "main")
    r.run(str(PRE_COMMIT), "install", "--hook-type", "pre-push")
    # 從別的本地分支推：hook 要看遠端 ref，不看本地分支名
    r.git("checkout", "-q", "-b", "work")
    return r


def _edit_prompt(r: Repo) -> None:
    r.write("prompts/demo.system.prompt", PROMPT.replace("假的", "改過的假"))


def test_main_push_is_gated_and_accept_then_commit_turns_green(repo: Repo) -> None:
    """驗收 1：提交不擋、推非主幹不擋；推主幹紅並列出兩個指令；accept、提交鎖檔後綠。"""
    _edit_prompt(repo)
    repo.git("commit", "-q", "-am", "改提示詞")            # 本機提交不檢查

    feature = repo.push("HEAD:feature")
    assert feature.returncode == 0, feature.stderr

    red = repo.push("HEAD:main")                            # 從 work 分支推到主幹
    output = red.stdout + red.stderr
    print(output)                                           # 進度要附紅的訊息原文
    assert red.returncode != 0
    assert "demo.system：檔案" in output
    assert "dev-prompts eval demo.system" in output
    assert "dev-prompts accept demo.system" in output

    repo.prompts("accept", "demo.system")
    not_committed = repo.push("HEAD:main")                  # 鎖檔寫了沒提交：推上去的是舊鎖檔
    assert not_committed.returncode != 0
    assert "鎖檔提交再推" in not_committed.stdout + not_committed.stderr

    repo.git("commit", "-q", "-am", "提示詞：直接更新")
    green = repo.push("HEAD:main")
    assert green.returncode == 0, green.stdout + green.stderr
    assert repo.lock()["demo.system"]["status"] == "未評估"
    repo.prompts("check")                                   # CI 的 check 也綠


def test_code_only_change_does_not_trigger_hook(repo: Repo) -> None:
    """驗收 4 前半：只改程式不改提示詞，hook 不觸發。"""
    repo.write("app.py", "VALUE = 2\n")
    repo.git("commit", "-q", "-am", "只改程式")
    result = repo.push("HEAD:main")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no files to check" in result.stdout + result.stderr


def test_hand_edited_lock_is_gated_on_main(repo: Repo) -> None:
    """驗收 4 後半：提示詞沒變、鎖檔被手改指紋，推主幹紅。"""
    data = json.loads((repo.root / "prompts.lock.json").read_text(encoding="utf-8"))
    data["prompts"]["demo.system"]["sha"] = "0000000000000000"
    repo.write("prompts.lock.json", json.dumps(data))
    repo.git("commit", "-q", "-am", "手改鎖檔")
    assert repo.push("HEAD:main").returncode != 0
