"""`dev.eval.cases.resolve_latest_cases_path`——版本單一來源。"""
from __future__ import annotations

import pytest

from dev.eval.cases import resolve_latest_cases_path


def test_picks_highest_version(tmp_path):
    (tmp_path / "cases.v4.json").write_text("{}")
    (tmp_path / "cases.v6.json").write_text("{}")
    (tmp_path / "cases.v5.json").write_text("{}")
    assert resolve_latest_cases_path(tmp_path).name == "cases.v6.json"


def test_ignores_non_matching_files(tmp_path):
    (tmp_path / "cases.v1.json").write_text("{}")
    (tmp_path / "README.md").write_text("")
    (tmp_path / "results").mkdir()
    assert resolve_latest_cases_path(tmp_path).name == "cases.v1.json"


def test_raises_when_no_cases_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        resolve_latest_cases_path(tmp_path)


def test_double_digit_versions_sort_numerically_not_lexically(tmp_path):
    """v10 要贏過 v9——字串排序會弄錯（"v10" < "v9"），必須按數字比較。"""
    (tmp_path / "cases.v9.json").write_text("{}")
    (tmp_path / "cases.v10.json").write_text("{}")
    assert resolve_latest_cases_path(tmp_path).name == "cases.v10.json"
