"""pytest 外掛：測試指名它驗哪個檢查點，結果連同 commit 寫進 JUnit XML。

在最上層的 conftest.py 打開：`pytest_plugins = ["dev.graphdoc.pytest_plugin"]`，再標測試：

    @pytest.mark.checkpoint("tool_calling")                          # 黑箱測試（預設）
    @pytest.mark.checkpoint("guardrails", method="code_check")       # 程式檢查
    @pytest.mark.checkpoint("guardrails", agent="my_agent")          # 一個 repo 有多個 agent 時要寫

跑的時候加 `--junitxml=junit.xml`。容器裡沒有 git 時用 `--graphdoc-commit` 給 commit。
"""
from __future__ import annotations

import pytest

from dev.graphdoc.evidence import CHECKPOINT_PROPERTY, COMMIT_PROPERTY, check_claim, git_commit


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--graphdoc-commit", default=None, help="這次測試跑的 commit，預設讀 git HEAD")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "checkpoint(id, method='black_box', agent=''): 這支測試驗哪個設計檢查點（dev.graphdoc）")


def _claim(checkpoint: str, *, method: str = "black_box", agent: str = "") -> str:
    check_claim(checkpoint, method, "@pytest.mark.checkpoint")
    if ";" in agent:
        raise ValueError(f"agent 不可含分號：{agent!r}")
    return f"{checkpoint};{method};{agent}"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    marked = [(item, list(item.iter_markers("checkpoint"))) for item in items]
    if not any(marks for _, marks in marked):
        return
    commit = config.getoption("--graphdoc-commit") or git_commit(config.rootpath)
    for item, marks in marked:
        for mark in marks:
            try:
                claim = _claim(*mark.args, **mark.kwargs)
            except (TypeError, ValueError) as e:
                raise pytest.UsageError(f"{item.nodeid}：{e}") from e
            item.user_properties.append((CHECKPOINT_PROPERTY, claim))
        if marks and commit:
            item.user_properties.append((COMMIT_PROPERTY, commit))
