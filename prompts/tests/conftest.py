"""命令列測試共用：一個假項目（設定檔、一支提示詞、鎖檔）。內容都是假的。"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from dev.prompts.cli import main

PROMPT_TEXT = "---\nmodel: fake-model\n---\n你是假的助手，今天是 {{today}}。\n"


def _write(root: Path, eval_commands: dict[str, str]) -> None:
    lines = ['directories = ["prompts"]', 'lock = "prompts.lock.json"', 'main_branch = "main"']
    if eval_commands:
        lines.append("[eval]")
        # JSON 字串也是合法的 TOML 基本字串：指令裡的引號照樣跳脫
        lines += [f"{json.dumps(name)} = {json.dumps(command)}" for name, command in eval_commands.items()]
    (root / "dev-prompts.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "prompts").mkdir(exist_ok=True)
    (root / "prompts" / "demo.system.prompt").write_text(PROMPT_TEXT, encoding="utf-8")


@pytest.fixture
def make_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    """寫好假項目、chdir 進去、清掉會影響命令列的環境變數，先 accept 一次建好鎖檔。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEV_PROMPTS_ACCEPT", raising=False)
    for var in ("PRE_COMMIT_REMOTE_BRANCH", "PRE_COMMIT_TO_REF", "PRE_COMMIT_FROM_REF"):
        monkeypatch.delenv(var, raising=False)

    def build(eval_commands: dict[str, str] | None = None) -> Path:
        _write(tmp_path, eval_commands or {})
        assert main(["accept", "demo.system"]) == 0
        return tmp_path

    return build


@pytest.fixture
def project(make_project: Callable[..., Path]) -> Path:
    return make_project()
