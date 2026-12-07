"""`git_short_sha` 只把「拿不到 git 資訊」變成 nogit，其他例外照樣往上丟。"""
from __future__ import annotations


import pytest

from dev.eval import run_tag


def test_git_missing_is_nogit(monkeypatch):
    def _no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(run_tag.subprocess, "run", _no_git)
    assert run_tag.git_short_sha() == "nogit"


def test_programming_error_is_not_swallowed(monkeypatch):
    def _boom(*a, **k):
        raise TypeError("非預期")
    monkeypatch.setattr(run_tag.subprocess, "run", _boom)
    with pytest.raises(TypeError):
        run_tag.git_short_sha()
