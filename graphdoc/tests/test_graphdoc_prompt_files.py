"""提示詞檔登記（驗收 6、7）：指紋三處一致、評估狀態欄、`--check` 照舊逐位元比對。

範例專案 `graphdoc_sample` 同時用兩種登記：`[[prompts]]` 模組＋常數名，
`[[prompt_files]]` 提示詞檔配 `prompt_lock`。
"""
from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from dev.graphdoc.check import check_files, generate
from dev.graphdoc.facts import default_paths
from dev.prompts import load_prompt
from dev.prompts.cli import main as prompts_cli
from graphdoc_sample.project import HERE, make_project

GOLDEN = Path(__file__).parent / "golden"


def _row(facts: dict, name: str) -> dict:
    return next(p for p in facts["prompts"] if p["name"] == name)


def _sample_copy(tmp_path: Path) -> Path:
    """範例專案的設定、提示詞、鎖檔複製一份，改它不動到版控裡的範例。"""
    dst = tmp_path / "sample"
    shutil.copytree(HERE, dst, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    return dst


def _project_at(config_dir: Path):
    return dataclasses.replace(make_project(), config_path=config_dir / "graphdoc.toml")


def test_fingerprint_same_in_load_prompt_graphdoc_and_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """驗收 6：同一支提示詞，load_prompt、graphdoc 文件、鎖檔（由 accept 寫）三處指紋相同；
    代入不同變數，指紋不變。"""
    sample = _sample_copy(tmp_path)
    (sample / "dev-prompts.toml").write_text('directories = ["prompts"]\n', encoding="utf-8")
    monkeypatch.chdir(sample)
    monkeypatch.delenv("DEV_PROMPTS_ACCEPT", raising=False)
    assert prompts_cli(["accept", "sample.reply"]) == 0

    prompt = load_prompt("sample.reply", sample / "prompts")
    _, _, facts = generate(_project_at(sample))
    lock = json.loads((sample / "prompts.lock.json").read_text(encoding="utf-8"))["prompts"]

    loaded, documented, locked = prompt.sha, _row(facts, "sample.reply")["sha256"], lock["sample.reply"]["sha"]
    assert loaded == documented == locked
    assert prompt.render(today="2026-01-01").sha == prompt.render(today="2026-12-31").sha == loaded


def test_status_column_reads_lock() -> None:
    md, _, facts = generate(make_project())
    assert _row(facts, "sample.reply")["status"] == "評估過（3/3）"
    assert _row(facts, "SAMPLE_PROMPT")["status"] == "—"      # 模組常數不歸鎖檔管
    assert "| 評估狀態 |" in md
    assert "你是範例助手" not in md                             # 不印全文的規則不變


def test_unevaluated_and_stale_lock_are_written_out(tmp_path: Path) -> None:
    sample = _sample_copy(tmp_path)
    lock_path = sample / "prompts.lock.json"
    data = json.loads(lock_path.read_text(encoding="utf-8"))

    data["prompts"]["sample.reply"].update(status="未評估", passed=None, total=None)
    lock_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _, _, facts = generate(_project_at(sample))
    assert _row(facts, "sample.reply")["status"] == "未評估"

    prompt_path = sample / "prompts" / "sample.reply.prompt"
    prompt_path.write_text(prompt_path.read_text(encoding="utf-8") + "多一句假的。\n", encoding="utf-8")
    md, _, facts = generate(_project_at(sample))
    status = _row(facts, "sample.reply")["status"]
    assert status.startswith("鎖檔對不上（鎖檔 ")
    assert status in md

    data["prompts"].pop("sample.reply")
    lock_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _, _, facts = generate(_project_at(sample))
    assert _row(facts, "sample.reply")["status"] == "鎖檔沒有"


def test_check_turns_red_when_prompt_file_or_lock_changes(tmp_path: Path) -> None:
    """驗收 7：`--check` 照舊逐位元比對；提示詞檔或鎖檔變了，文件沒重產就紅。"""
    sample = _sample_copy(tmp_path)
    md, json_text, facts = generate(_project_at(sample))
    assert check_files(*default_paths(GOLDEN, "sample_agent"), md, json_text, facts) == []

    lock_path = sample / "prompts.lock.json"
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    data["prompts"]["sample.reply"]["status"] = "評估不過"
    lock_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    md, json_text, facts = generate(_project_at(sample))
    assert check_files(*default_paths(GOLDEN, "sample_agent"), md, json_text, facts)


def test_prompt_files_and_module_prompts_cannot_share_a_name() -> None:
    from dev.contracts.doc_config import GeneratorConfig

    with pytest.raises(ValueError, match="名稱重複登記"):
        GeneratorConfig.from_mapping({
            "title": "假",
            "prompts": [{"module": "m", "name": "same"}],
            "prompt_files": [{"path": "prompts/same.prompt"}],
        })
