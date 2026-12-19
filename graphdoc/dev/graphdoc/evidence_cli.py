"""命令列：讀測試與評估的結果檔，產出 `<slug>.evidence.json` 與 `<slug>.evidence.md`。

    graphdoc-evidence --facts docs/graph/my_agent.facts.json --junit junit.xml --eval report.json --out build

只產生，不因為沒有印證或失敗而回非 0：要不要擋由項目決定。輸入讀不懂照樣丟錯。
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from dev.graphdoc.evidence import evidence_facts, fingerprint_at, git_commit, read_eval, read_junit
from dev.graphdoc.evidence_render import render_evidence
from dev.graphdoc.text import dump_json


def run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="graphdoc-evidence", description="由測試與評估結果產生檢查點印證檔")
    parser.add_argument("--facts", required=True, type=Path, help="graphdoc 產的 <slug>.facts.json")
    parser.add_argument("--junit", action="append", default=[], type=Path, help="JUnit XML，可以給多次")
    parser.add_argument("--eval", action="append", default=[], type=Path, help="dev.eval 的報告 JSON，可以給多次")
    parser.add_argument("--out", required=True, type=Path, help="產出目錄")
    parser.add_argument("--commit", help="目前的 commit，預設讀 git HEAD")
    args = parser.parse_args(argv)

    commit = args.commit or git_commit()
    if commit is None:
        parser.error("不在 git 裡，讀不到目前的 commit：用 --commit 給")
    results = [r for p in args.junit for r in read_junit(p)] + [r for p in args.eval for r in read_eval(p)]
    evidence = evidence_facts(json.loads(args.facts.read_text(encoding="utf-8")), results, commit,
                              functools.partial(fingerprint_at, args.facts))
    args.out.mkdir(parents=True, exist_ok=True)
    stem = args.out / evidence["slug"]
    stem.with_name(f"{stem.name}.evidence.json").write_text(dump_json(evidence), encoding="utf-8")
    stem.with_name(f"{stem.name}.evidence.md").write_text(render_evidence(evidence), encoding="utf-8")
    return 0


def main() -> None:
    sys.exit(run())
