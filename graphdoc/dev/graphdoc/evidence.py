"""檢查點「做對沒有」那一欄：由測試與評估的結果檔算出來，不讀任何宣告當作印證。

| 狀態 | 意思 |
|---|---|
| `failed` | 指名它的案例，最近一次有任何一個沒過 |
| `verified` | 指名它的案例，最近一次全過 |
| `unverifiable` | 沒有結果，設定檔宣告驗不到並寫了理由類別 |
| `unverified` | 沒有結果 |

`stale`：算進來的結果裡，有任何一個不是在目前這個 commit 跑的。結果檔沒寫 commit 也算，
不知道驗的是哪一版就不能當成現在的印證。

同一筆案例在多份結果檔出現時只取最近一次；同一個 commit 有過也有沒過時算沒過。評估案例連案例集
檔名一起認，兩份案例集可以有同名的案例。跳過的測試、沒有任何斷言的評估案例不算結果。
"""
from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dev.contracts.checkpoint import CHECKPOINT_IDS

METHODS = ("black_box", "code_check", "eval")
#: pytest 外掛寫進 JUnit XML 的 property 名稱
CHECKPOINT_PROPERTY = "graphdoc.checkpoint"
COMMIT_PROPERTY = "graphdoc.commit"
DIRTY = "-dirty"
_SOURCES = (":(top)*.py", ":(top)*.toml", ":(top)*.prompt")
_SHORT_SHA = re.compile(r"[0-9a-f]{7,}")


@dataclass(frozen=True)
class Result:
    """一筆案例對一個檢查點的一次結果。`agent` 是 None 代表沒指名，算給每個 agent。"""

    checkpoint: str
    method: str
    source: str
    case: str
    passed: bool
    commit: str | None
    date: datetime
    agent: str | None = None
    suite: str = ""   # 評估的案例集檔名


def check_claim(checkpoint: str, method: str, where: str) -> None:
    if checkpoint not in CHECKPOINT_IDS:
        raise ValueError(f"{where} 的 {checkpoint!r} 不是檢查點 id；合法值：{list(CHECKPOINT_IDS)}")
    if method not in METHODS:
        raise ValueError(f"{where} 的印證方式 {method!r} 不是合法值：{list(METHODS)}")


def git_commit(cwd: Path | None = None) -> str | None:
    """目前的 commit；有改動沒提交時加 `-dirty`，不會跟任何 commit 相等。不在 git 裡回 None。

    還沒加進 git 的檔只看 `_SOURCES`：測試報告這類產物也是未追蹤的檔，算進來就永遠是 dirty。"""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    try:
        sha = git("rev-parse", "HEAD")
        changed = git("status", "--porcelain", "--untracked-files=no")
        added = git("status", "--porcelain", "--untracked-files=all", "--", *_SOURCES)
        return sha + (DIRTY if changed or added else "")
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def same_commit(a: str | None, b: str) -> bool:
    """同一個 commit。收縮寫（7 碼以上）；`-dirty` 的不等於任何 commit。"""
    if a is None or a.endswith(DIRTY) or b.endswith(DIRTY):
        return False
    if a == b:
        return True
    return bool(_SHORT_SHA.fullmatch(a) and _SHORT_SHA.fullmatch(b)) and (a.startswith(b) or b.startswith(a))


def _date(raw: object, where: str) -> datetime:
    if not isinstance(raw, str):
        raise ValueError(f"{where} 沒有執行時間")
    return datetime.fromisoformat(raw).astimezone(UTC)   # 沒帶時區的（舊版 pytest）是本機時間


def read_junit(path: Path) -> list[Result]:
    """JUnit XML。只看 `dev.graphdoc.pytest_plugin` 標過檢查點的測試。"""
    results = []
    for suite in ET.parse(path).getroot().iter("testsuite"):
        for case in suite.iterfind("testcase"):
            props = [(p.get("name"), p.get("value") or "") for p in case.iterfind("properties/property")]
            claims = [v for k, v in props if k == CHECKPOINT_PROPERTY]
            if not claims or case.find("skipped") is not None:
                continue
            name = f"{case.get('classname')}::{case.get('name')}"
            commit = next((v for k, v in props if k == COMMIT_PROPERTY), None)
            passed = case.find("failure") is None and case.find("error") is None
            when = _date(suite.get("timestamp"), path.name)
            for claim in claims:
                checkpoint, method, agent = claim.split(";")
                check_claim(checkpoint, method, f"{path.name} 的 {name}")
                results.append(Result(checkpoint, method, path.name, name, passed, commit, when, agent or None))
    return results


def read_eval(path: Path) -> list[Result]:
    """`dev.eval` 的評估報告。能力量測（`capability_probe`）單次抽樣不定生死，不算印證；
    一條斷言都沒有的、只有暫定政策斷言的也不算，它們一定是通過。"""
    report = json.loads(path.read_text(encoding="utf-8"))
    results = []
    for row in report["results"]:
        claimed = row.get("checkpoints") or []
        if not claimed or row.get("measurement_kind") == "capability_probe" or not row["assertions"]:
            continue
        when = _date(report.get("run_at"), path.name)
        for checkpoint in claimed:
            check_claim(checkpoint, "eval", f"{path.name} 的案例 {row['id']}")
            results.append(Result(checkpoint, "eval", path.name, row["id"], bool(row["passed"]),
                                  report.get("commit"), when, suite=report.get("cases_file") or ""))
    return results


def _latest(results: Iterable[Result]) -> list[Result]:
    """每筆案例最近一次的結果，新的在前。跟最近一次同一個 commit 而沒過的優先：
    同樣的程式有過有沒過，是不穩定，或是兩個套件撞名，都不能當成通過。"""
    runs: dict[tuple[str, str, str], list[Result]] = {}
    for r in results:
        runs.setdefault((r.method, r.suite, r.case), []).append(r)
    picked = []
    for _, same in sorted(runs.items()):
        last = max(same, key=lambda r: r.date)
        picked.append(max((r for r in same if r.commit == last.commit), key=lambda r: (not r.passed, r.date)))
    return sorted(picked, key=lambda r: r.date, reverse=True)


def _row(r: Result, commit: str) -> dict[str, Any]:
    return {"method": r.method, "source": r.source, "case": r.case, "passed": r.passed, "commit": r.commit,
            "date": r.date.isoformat(timespec="seconds"), "stale": not same_commit(r.commit, commit)}


def evidence_facts(facts: Mapping[str, Any], results: Sequence[Result], commit: str) -> dict[str, Any]:
    """設計文件的 facts ＋ 執行結果 → 印證檔的內容。"""
    items = facts["checkpoints"].get("items")
    if items is None:
        raise ValueError(f"{facts['slug']} 的 facts 沒有 checkpoints.items：先用這一版的 graphdoc 重產設計文件")
    rows = []
    for item in items:
        mine = _latest(r for r in results
                       if r.checkpoint == item["checkpoint"] and r.agent in (None, facts["slug"]))
        counted = [_row(r, commit) for r in mine]
        failed = [r for r in counted if not r["passed"]]
        if counted:
            status = "failed" if failed else "verified"
        else:
            status = "unverifiable" if item["unverifiable"] else "unverified"
        rows.append({
            "checkpoint": item["checkpoint"],
            "structure": item["structure"]["state"],
            "status": status,
            "stale": any(r["stale"] for r in counted),
            "unverifiable": item["unverifiable"] if status == "unverifiable" else None,
            "latest": next(iter(failed or counted), None),
            "results": counted,
        })
    return {"schema": 1, "slug": facts["slug"], "title": facts["title"], "commit": commit, "items": rows}
