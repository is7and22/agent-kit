"""命令列：`graphdoc --project 模組:名稱 --out 目錄 [--check] [--require-declared]`。

| 旗標 | 做什麼 | 失敗時 |
|---|---|---|
| （無） | 產出 `<slug>.md` 與 `<slug>.facts.json` | — |
| `--check` | 重產並與目錄中的兩份逐位元比對，另查不變量回歸 | 結束碼 1 |
| `--require-declared` | 任何節點、tool、檢查點是「未宣告」 | 結束碼 1 |

帶 `--check` 或 `--require-declared` 時另查兩件事：標籤檔有節點寫了 group，每個圖節點都要寫；項目登記的
結構規則都守住。
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from dev.graphdoc.check import check_files, generate, group_errors, undeclared_errors
from dev.graphdoc.facts import default_paths
from dev.graphdoc.project import load_project
from dev.graphdoc.structure import rule_errors


def run(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="graphdoc", description="由宣告產生 agent 說明文件")
    parser.add_argument("--project", required=True, help="GraphDocProject 的位置，寫成 模組:名稱")
    parser.add_argument("--out", required=True, type=Path, help="產出目錄")
    parser.add_argument("--check", action="store_true", help="只比對，不寫檔")
    parser.add_argument("--require-declared", action="store_true", help="有未宣告就失敗")
    args = parser.parse_args(argv)

    project = load_project(args.project)
    md, json_text, facts = generate(project)
    md_path, json_path = default_paths(args.out, project.slug)

    errors: list[str] = []
    if args.check:
        errors += check_files(md_path, json_path, md, json_text, facts)
    else:
        args.out.mkdir(parents=True, exist_ok=True)
        md_path.write_text(md, encoding="utf-8")
        json_path.write_text(json_text, encoding="utf-8")
    if args.require_declared:
        errors += undeclared_errors(facts)
    if args.check or args.require_declared:
        errors += group_errors(facts) + rule_errors(facts)

    for line in errors:
        print(line, file=sys.stderr)
    return 1 if errors else 0


def main() -> None:
    sys.exit(run())
