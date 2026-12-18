from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import trace_fixture

from dev.ingest import Question, load_questions, trace_misses
from dev.ingest.trace import containing_chunks, longest_common_run, main

HERE = Path(__file__).parent
QUESTIONS = HERE / "data" / "trace_questions.jsonl"


async def _stages(k: int) -> dict[str, str]:
    setup = await trace_fixture.setup()
    out: dict[str, str] = {}
    async for t in trace_misses(load_questions(QUESTIONS), setup.reader_outputs, setup.store, setup.retriever, k, visible=setup.visible):
        out[t.question_id] = t.stage
    return out


def _expected(question_id: str) -> str:
    prefix = question_id.split("-")[0]
    return "expect_none" if prefix == "none" else prefix


def test_question_set_covers_each_stage_at_least_twice() -> None:
    ids = [q.id for q in load_questions(QUESTIONS)]
    assert len(ids) == 10
    for stage in ("read", "chunk", "retrieve", "hit"):
        assert sum(_expected(i) == stage for i in ids) >= 2


async def test_every_stage_judged_right() -> None:
    stages = await _stages(trace_fixture.K)
    assert stages == {qid: _expected(qid) for qid in stages}


async def test_read_loss_is_read_not_chunk() -> None:
    """讀檔漏掉的引文，切段裡當然也沒有；先判讀檔，不能判成切段。"""
    stages = await _stages(trace_fixture.K)
    assert stages["read-1"] == stages["read-2"] == "read"


async def test_quote_across_two_chunks_is_chunk_not_retrieve() -> None:
    stages = await _stages(trace_fixture.K)
    assert stages["chunk-1"] == stages["chunk-2"] == "chunk"


async def test_rank_just_outside_k_is_retrieve_and_becomes_hit_with_larger_k() -> None:
    assert (await _stages(trace_fixture.K))["retrieve-1"] == "retrieve"
    assert (await _stages(trace_fixture.K + 1))["retrieve-1"] == "hit"


def test_cli_writes_jsonl_with_expected_stages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "trace.jsonl"
    monkeypatch.chdir(HERE)
    main(["--questions", str(QUESTIONS), "--setup", "trace_fixture:setup", "-k", str(trace_fixture.K), "--out", str(out)])
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert {r["question_id"]: r["stage"] for r in rows} == {r["question_id"]: _expected(r["question_id"]) for r in rows}
    first = rows[0]
    assert set(first) == {"question_id", "question", "gold_entry_id", "evidence", "stage", "parsed_hit", "chunk_ids_containing", "retrieved"}
    assert set(first["retrieved"][0]) == {"chunk_id", "rank", "score", "text"}
    assert all(len(r["text"]) <= 200 for row in rows for r in row["retrieved"])


def test_cli_entry_point_installed() -> None:
    result = subprocess.run([sys.executable, "-m", "dev.ingest.trace", "--help"], capture_output=True, text=True, check=True)
    assert "--setup" in result.stdout


def test_longest_common_run_and_overlap_threshold() -> None:
    assert longest_common_run("甲乙丙丁", "乙丙丁戊") == 3
    from dev.ingest import Chunk

    chunk = Chunk(entry_id="e", seq=0, text="甲乙丙丁戊", heading_path=(), page_start=None, page_end=None, chunker_version="v")
    assert containing_chunks("乙丙丁戊己", [chunk], overlap=0.8) == ["e#0"]
    assert containing_chunks("乙丙丁戊己", [chunk], overlap=0.9) == []


async def test_gold_entry_missing_from_reader_outputs_is_an_error_not_read() -> None:
    setup = await trace_fixture.setup()
    q = Question.from_dict({"id": "typo", "question": "?", "gold": [{"entry_id": "rulez", "evidence": "x"}]})
    with pytest.raises(ValueError, match="rulez"):
        async for _ in trace_misses([q], setup.reader_outputs, setup.store, setup.retriever, 3, visible=setup.visible):
            pass


def test_question_without_gold_must_say_expect_none() -> None:
    with pytest.raises(ValueError, match="expect_none"):
        Question.from_dict({"id": "x", "question": "?", "gold": []})
