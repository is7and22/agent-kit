"""未命中題追查：評估題沒命中時，判斷錯在讀檔、切段還是檢索。輸出 JSONL 給 AI 讀。

## 題目檔（JSONL，一行一題）

    {"id": "q1", "question": "期刊可以借多久？", "gold": [{"entry_id": "rules", "evidence": "借期為七天"}]}
    {"id": "q9", "question": "停車場幾點關？", "gold": [], "expect_none": true}

- `gold`：每筆 `entry_id` 與選填 `evidence`（從原文逐字複製的一到數句）
- 沒有 `evidence` 的 gold 只判條目層級：前 k 名有這個條目的段就算命中
- `expect_none`：這題本來就不該有答案，輸出 stage `expect_none` 與前 k 名，誤命中由讀的人看分數判斷

## 判定順序（比對前去掉所有空白）

1. 引文不在讀出的文字裡 → `read`
2. 在讀出的文字裡、但沒有任何一段包含它（被切斷）→ `chunk`。跨段引文：一段含引文的最長連續片段
   佔引文長度的比例達 `overlap` 才算包含
3. 有段包含、但不在前 k 名 → `retrieve`
4. 在前 k 名 → `hit`

## 命令列

    dev-ingest-trace --questions q.jsonl --setup my_project.kb_trace:setup -k 5 > misses.jsonl

`--setup` 指到項目的一個函式（可以是 async），不帶參數，回傳 `TraceSetup`：讀檔結果、切塊儲存、
檢索器、可見條件。本子套件不知道項目的資料庫與模型，所以由項目組好交過來。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import sys
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from dev.ingest.model import Chunk, MissTrace, ParsedDocument, Retrieved, Stage
from dev.ingest.retriever import Retriever
from dev.ingest.store import ChunkStore, VisibilityFilter


@dataclass(frozen=True)
class Gold:
    entry_id: str
    evidence: str | None = None


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    gold: tuple[Gold, ...] = ()
    expect_none: bool = False

    @staticmethod
    def from_dict(data: Mapping[str, object]) -> Question:
        gold_raw = data.get("gold") or []
        if not isinstance(gold_raw, list):
            raise ValueError(f"題目 {data.get('id')!r} 的 gold 要是陣列")
        gold: list[Gold] = []
        for g in gold_raw:
            if not isinstance(g, dict) or "entry_id" not in g:
                raise ValueError(f"題目 {data.get('id')!r} 的 gold 每筆要有 entry_id")
            evidence = g.get("evidence")
            gold.append(Gold(entry_id=str(g["entry_id"]), evidence=None if evidence in (None, "") else str(evidence)))
        expect_none = bool(data.get("expect_none", False))
        if not gold and not expect_none:
            raise ValueError(f"題目 {data.get('id')!r} 沒有 gold 也沒標 expect_none")
        return Question(id=str(data["id"]), question=str(data["question"]), gold=tuple(gold), expect_none=expect_none)


def load_questions(path: str | Path) -> list[Question]:
    out: list[Question] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            out.append(Question.from_dict(json.loads(line)))
        except (ValueError, KeyError) as e:
            raise ValueError(f"{path}:{lineno}: {e}") from e
    return out


@dataclass(frozen=True)
class TraceSetup:
    """`reader_outputs`：條目 id → 讀檔結果（`ParsedDocument`）或純文字條目的原文。"""

    reader_outputs: Mapping[str, ParsedDocument | str]
    store: ChunkStore
    retriever: Retriever
    visible: VisibilityFilter


def normalize(text: str) -> str:
    return "".join(text.split())


def longest_common_run(needle: str, hay: str) -> int:
    """needle 在 hay 裡最長的連續片段長度。"""
    best = 0
    # needle 通常是一兩句，hay 是一段；O(len(needle)^2) 的子字串查找夠用
    for i in range(len(needle)):
        lo, hi = best + 1, len(needle) - i
        while lo <= hi:
            mid = (lo + hi) // 2
            if needle[i : i + mid] in hay:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
    return best


def containing_chunks(evidence: str, chunks: Iterable[Chunk], overlap: float) -> list[str]:
    ev = normalize(evidence)
    hits: list[str] = []
    for chunk in chunks:
        body = normalize(chunk.body)
        if ev in body or (ev and longest_common_run(ev, body) / len(ev) >= overlap):
            hits.append(chunk.id)
    return hits


def _read_text(output: ParsedDocument | str) -> str:
    return output.text() if isinstance(output, ParsedDocument) else output


async def trace_misses(
    questions: Sequence[Question],
    reader_outputs: Mapping[str, ParsedDocument | str],
    store: ChunkStore,
    retriever: Retriever,
    k: int,
    *,
    visible: VisibilityFilter,
    overlap: float = 0.9,
) -> AsyncIterator[MissTrace]:
    """每題每個 gold 一筆；`expect_none` 的題一筆。命中的也輸出（stage `hit`），讀的人自己濾。"""
    if not 0 < overlap <= 1:
        raise ValueError("overlap 要在 (0, 1]")
    for q in questions:
        retrieved = tuple(await retriever.search(q.question, k, visible=visible))
        if q.expect_none:
            yield MissTrace(
                question_id=q.id, question=q.question, gold_entry_id=None, evidence=None,
                stage="expect_none", parsed_hit=None, chunk_ids_containing=(), retrieved=retrieved,
            )
            continue
        for gold in q.gold:
            yield await _trace_one(q, gold, reader_outputs, store, retrieved, overlap)


async def _trace_one(
    q: Question,
    gold: Gold,
    reader_outputs: Mapping[str, ParsedDocument | str],
    store: ChunkStore,
    retrieved: tuple[Retrieved, ...],
    overlap: float,
) -> MissTrace:
    top_ids = {r.chunk.id for r in retrieved}
    if gold.evidence is None:
        hit = any(r.chunk.entry_id == gold.entry_id for r in retrieved)
        return MissTrace(
            question_id=q.id, question=q.question, gold_entry_id=gold.entry_id, evidence=None,
            stage="hit" if hit else "retrieve", parsed_hit=None, chunk_ids_containing=(), retrieved=retrieved,
        )
    if gold.entry_id not in reader_outputs:
        # 不能當成「讀檔漏字」：那會讓人去查 OCR，實際是題目的 entry_id 打錯或 setup 漏給
        raise ValueError(f"題目 {q.id} 的 gold {gold.entry_id!r} 不在 reader_outputs 裡（entry_id 打錯，或 --setup 沒給這個條目）")
    text = _read_text(reader_outputs[gold.entry_id])
    parsed_hit = normalize(gold.evidence) in normalize(text)
    containing = tuple(containing_chunks(gold.evidence, await store.entry_chunks(gold.entry_id), overlap))
    stage: Stage
    if not parsed_hit:
        stage = "read"
    elif not containing:
        stage = "chunk"
    elif top_ids.isdisjoint(containing):
        stage = "retrieve"
    else:
        stage = "hit"
    return MissTrace(
        question_id=q.id, question=q.question, gold_entry_id=gold.entry_id, evidence=gold.evidence,
        stage=stage, parsed_hit=parsed_hit, chunk_ids_containing=containing, retrieved=retrieved,
    )


async def _load_setup(target: str) -> TraceSetup:
    module_name, _, attr = target.partition(":")
    if not module_name or not attr:
        raise SystemExit(f"--setup 要寫成 模組:函式，拿到 {target!r}")
    factory = getattr(importlib.import_module(module_name), attr)  # 命令列給的「模組:函式」，只能動態取
    result = factory()
    if inspect.isawaitable(result):
        result = await result
    if not isinstance(result, TraceSetup):
        raise SystemExit(f"{target} 要回傳 TraceSetup，拿到 {type(result).__name__}")
    return result


async def _run(args: argparse.Namespace) -> None:
    setup = await _load_setup(args.setup)
    questions = load_questions(args.questions)
    out = open(args.out, "w", encoding="utf-8") if args.out else sys.stdout  # stdout 不能關
    try:
        async for trace in trace_misses(
            questions, setup.reader_outputs, setup.store, setup.retriever, args.k, visible=setup.visible, overlap=args.overlap
        ):
            out.write(json.dumps(trace.to_dict(), ensure_ascii=False) + "\n")
    finally:
        if out is not sys.stdout:
            out.close()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="dev-ingest-trace", description="評估題未命中追查：每題判 read／chunk／retrieve／hit，輸出 JSONL")
    parser.add_argument("--questions", required=True, help="題目檔（JSONL）")
    parser.add_argument("--setup", required=True, help="模組:函式，回傳 TraceSetup")
    parser.add_argument("-k", type=int, default=5, help="看前幾名")
    parser.add_argument("--overlap", type=float, default=0.9, help="跨段引文：一段含引文的比例達多少算包含")
    parser.add_argument("--out", help="輸出檔，不給就寫 stdout")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path.cwd()))  # 讓 --setup 找得到目前目錄下的項目模組
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
