"""提示詞檔：YAML 段、代入、指紋。"""
from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest

from dev.prompts import (
    MissingVariablesError,
    PromptFileError,
    PromptLibrary,
    fingerprint,
    load_prompt,
    parse_prompt,
    prompt_names,
)

SAMPLE = """---
name: demo.system
model: fake-model
config:
  temperature: 0.1
---
你是假的助手。今天是 {{today}}，使用者是 {{ user }}。
JSON 範例照抄：{"a": 1}；{{#if x}} 不是變數，原樣留著。
"""


def test_frontmatter_fields_and_body() -> None:
    p = parse_prompt("demo.system", SAMPLE)
    assert p.model == "fake-model"
    assert p.config == {"temperature": 0.1}
    assert p.template.startswith("你是假的助手。")
    assert not p.template.endswith("\n")
    assert p.variables == {"today", "user"}


def test_render_substitutes_and_leaves_other_braces() -> None:
    text = parse_prompt("demo.system", SAMPLE).render(today="2026-01-01", user="甲").text
    assert "今天是 2026-01-01，使用者是 甲。" in text
    assert '{"a": 1}' in text and "{{#if x}}" in text


def test_missing_variable_raises_instead_of_leaving_blank() -> None:
    with pytest.raises(MissingVariablesError, match="user"):
        parse_prompt("demo.system", SAMPLE).render(today="2026-01-01")


def test_substituted_value_is_not_rescanned() -> None:
    text = parse_prompt("demo.system", SAMPLE).render(today="{{user}}", user="甲").text
    assert "今天是 {{user}}" in text


def test_fingerprint_is_on_raw_file_not_rendered_text() -> None:
    p = parse_prompt("demo.system", SAMPLE)
    a = p.render(today="2026-01-01", user="甲")
    b = p.render(today="2026-12-31", user="乙")
    assert a.text != b.text
    assert a.sha == b.sha == p.sha == fingerprint(SAMPLE)


def test_fingerprint_covers_frontmatter_and_ignores_crlf() -> None:
    p = parse_prompt("demo.system", SAMPLE)
    assert parse_prompt("demo.system", SAMPLE.replace("0.1", "0.2")).sha != p.sha
    assert parse_prompt("demo.system", SAMPLE.replace("\n", "\r\n")).sha == p.sha


def test_name_in_frontmatter_must_match_file_name() -> None:
    with pytest.raises(PromptFileError, match="跟檔名不同"):
        parse_prompt("other", SAMPLE)


def test_unclosed_frontmatter_raises() -> None:
    with pytest.raises(PromptFileError, match="沒有收尾"):
        parse_prompt("x", "---\nmodel: a\n本文")


def test_file_without_frontmatter_is_all_body() -> None:
    p = parse_prompt("plain", "只有本文\n")
    assert p.template == "只有本文" and p.model is None


def test_load_from_directory_and_library(tmp_path: Path) -> None:
    (tmp_path / "demo.system.prompt").write_text(SAMPLE, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("不是提示詞", encoding="utf-8")
    assert load_prompt("demo.system", tmp_path).sha == fingerprint(SAMPLE)
    assert prompt_names(tmp_path) == ["demo.system"]
    assert PromptLibrary(str(tmp_path)).load("demo.system").name == "demo.system"
    with pytest.raises(FileNotFoundError, match="nope"):
        load_prompt("nope", tmp_path)


def test_load_from_package_resources() -> None:
    """隨套件發行的提示詞用套件資源載入（kit 自己的意圖分類提示詞）。"""
    prompt = load_prompt("chat.intent_classifier", files("dev.chat") / "prompts")
    assert prompt.variables == {"intent_lines", "names"}
