"""`build_run_tag()`、`git_short_sha()`，見 `run_tag.py` 模組 docstring。

核心金絲雀是「同一天內不同時間重跑要產生不同 tag」：`run_name` 只到日的粒度時，
同一天重跑會落進同一個 experiment，後面覆蓋前面。
"""
from __future__ import annotations

from datetime import datetime, UTC
from pathlib import Path

from dev.eval.run_tag import build_run_tag, git_short_sha


def test_same_day_different_seconds_produce_different_tags():
    """核心金絲雀：這條紅了就代表碰撞修復又退回「只到日」的粒度。"""
    common = dict(cases_version="v9", extractor_tag="model-a", git_sha="86f38139")
    tag_a = build_run_tag(**common, now=datetime(2026, 9, 3, 8, 27, 0, tzinfo=UTC))
    tag_b = build_run_tag(**common, now=datetime(2026, 9, 3, 8, 37, 5, tzinfo=UTC))
    assert tag_a != tag_b


def test_same_inputs_are_deterministic():
    common = dict(
        cases_version="v9", extractor_tag="model-a", git_sha="86f38139",
        now=datetime(2026, 9, 3, 8, 27, 0, tzinfo=UTC),
    )
    assert build_run_tag(**common) == build_run_tag(**common)


def test_tag_contains_all_four_components_for_traceability():
    tag = build_run_tag(
        cases_version="v9", extractor_tag="model-a", git_sha="86f38139",
        now=datetime(2026, 9, 3, 8, 27, 5, tzinfo=UTC),
    )
    assert tag == "v9_2026-09-03T082705Z_model-a_86f38139"


def test_git_short_sha_falls_back_to_nogit_outside_a_repo(tmp_path: Path):
    assert git_short_sha(cwd=tmp_path) == "nogit"


def test_git_short_sha_returns_short_hex_inside_this_repo():
    sha = git_short_sha(cwd=Path(__file__).resolve().parent)
    assert sha != "nogit"
    assert 4 <= len(sha) <= 12
    assert all(c in "0123456789abcdef" for c in sha)


def test_prompt_sha_is_appended_so_results_show_which_prompt_version():
    common = dict(cases_version="v9", extractor_tag="model-a", git_sha="86f38139",
                  now=datetime(2026, 9, 3, 8, 27, 5, tzinfo=UTC))
    assert build_run_tag(**common, prompt_sha="0123456789abcdef") == (
        "v9_2026-09-03T082705Z_model-a_86f38139_p0123456789abcdef")
    # 不給就跟以前一樣：既有的結果檔名不變
    assert build_run_tag(**common, prompt_sha=None) == build_run_tag(**common)
