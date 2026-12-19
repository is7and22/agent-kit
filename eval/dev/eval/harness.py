"""通用評估編排：載入案例、呼叫項目的 `EvalAdapter`、比對、組裝基礎報告。

## 沒有自己的 CLI 入口

`run_all()` 只回傳報告的通用部分（`run_at`、`cases_file`、`cases_version`、
`summary`、`results`）。這一輪的定位說明、用了哪個 LLM 與 prompt 版本這類欄位需要
項目知識，`dev.eval` 不該知道。呼叫端拿到基礎報告後自己 `dict.update()` 補上、
決定輸出檔名，再呼叫 `write_report()`。

## 回歸測試 vs 能力量測（`measurement_kind: capability_probe`）

`compare_case()` 的二元 pass/fail 假設期望結果是確定性的：同一份輸入、同一個沒壞
的系統，永遠該過。但有些案例斷言的是模型本身機率性的能力（例如判斷一句雙重否定
的極性），單次抽樣會把「模型在這件事上本來就沒有穩定立場」誤判成「跑壞了」或
「這次剛好過」。

回歸測試問「我們把什麼弄壞了嗎」，要確定性；能力量測問「這個模型做得到嗎、多穩」，
要抽樣。案例的 `metadata.measurement_kind` 標 `"capability_probe"` 時，`run_all()`
把它從 `summary.total/passed/failed` 排除，改列在 `summary.capability_probes`
（只記這次的結果，不定生死）。基準率、量測模型、退化門檻等由案例作者記在
`metadata.capability_probe`，`dev.eval` 不解讀。

這是過渡版：完整做法要支援跑 k 次聚合、與基準比對、低於門檻才報警，尚未實作。

## `depth_reached` 不由這裡推導

「這筆案例跑到多深」要知道哪些事件在該項目代表什麼深度，是項目知識。由 adapter
算好附在最後一輪觀察值的 `depth_reached` 鍵上，這裡原樣放進報告，不解讀、不提供
預設；沒附加就是 `None`。見 `dev.eval.ports.EvalAdapter`。
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from dev.eval.cases import load_cases
from dev.eval.comparator import compare_case, count_assertions
from dev.eval.events import check_extra_events, validate_event_names
from dev.eval.ports import EvalAdapter


async def run_all(
    cases_path: Path,
    adapter: EvalAdapter,
    *,
    verbose: bool = False,
    extra_events: Mapping[str, str] | None = None,
    commit: str | None = None,
) -> dict:
    """跑整份案例集，回傳報告的通用部分。項目專屬欄位由呼叫端自己補，見模組
    docstring。

    每筆案例的 observations 跑完立刻過 `validate_event_names()`，未登記的事件名稱
    在這裡就 raise，不會混進結果檔才被發現。

    `extra_events`：只有這個項目用的事件表（名稱 → 一句說明），與
    `dev.eval.events.KNOWN_EVENTS` 合併後驗證。表本身在跑任何案例之前先檢查，
    重名或缺說明不必等第一筆案例打完模型才發現。見 `dev.eval.events` 模組 docstring。
    """
    data = load_cases(cases_path)
    return await run_cases(
        data, adapter, cases_file=cases_path.name, verbose=verbose, extra_events=extra_events, commit=commit
    )


async def run_cases(
    data: Mapping[str, Any],
    adapter: EvalAdapter,
    *,
    cases_file: str,
    verbose: bool = False,
    extra_events: Mapping[str, str] | None = None,
    commit: str | None = None,
) -> dict:
    """跑已經讀進來的案例集（`{"version", "items"}`），其餘同 `run_all`。

    案例不在檔案裡時用這支，例如 `dev.eval.recorded.load_recorded_cases` 讀出來的
    已收案例。`cases_file` 是報告裡記的來源名稱。

    `commit`：這次評估跑在哪個 commit，由呼叫端給，原樣寫進報告。案例的 `metadata.checkpoints`
    （它驗哪幾個設計檢查點）也原樣帶進結果。graphdoc 的印證指令靠這兩個判斷印證了什麼、有沒有過期。
    """
    check_extra_events(extra_events)
    results = []
    for case in data["items"]:
        observations = await adapter.run_case(case, verbose=verbose)
        validate_event_names(observations, extra_events)
        comparison = compare_case(case["id"], case["expected_output"], observations)
        result = {
            "id": case["id"],
            "title": case["metadata"].get("title"),
            "bucket": case["metadata"].get("bucket"),
            "measurement_kind": case["metadata"].get("measurement_kind"),
            "checkpoints": list(case["metadata"].get("checkpoints") or ()),
            "passed": comparison.passed,
            "assertions": count_assertions(case["expected_output"]),
            "first_divergence_turn": comparison.first_divergence_turn,
            "depth_reached": observations[-1].get("depth_reached") if observations else None,
            "divergences": [
                {"turn_index": d.turn_index, "kind": d.kind, "detail": d.detail}
                for d in comparison.divergences
            ],
            # 暫定政策的斷言（見 dev.eval.comparator 模組 docstring）：跑了、報結果，
            # 但不計入上面的 passed/divergences。空 list 代表這筆案例沒有這類斷言。
            "pending_policy_results": [
                {"policy": p.policy, "reason": p.reason, "asserts": p.asserts}
                for p in comparison.pending_policy_results
            ],
            "turns": observations,
        }
        results.append(result)
        if verbose:
            status = "PASS" if comparison.passed else f"FAIL (turn {comparison.first_divergence_turn})"
            print(f"[{case['id']}] {status} — {case['metadata'].get('title')}")

    # capability_probe 案例不進二元 pass/fail 計數，見模組 docstring。這次的結果
    # 仍記在 summary.capability_probes 供人讀。
    regression_results = [r for r in results if r["measurement_kind"] != "capability_probe"]
    probe_results = [r for r in results if r["measurement_kind"] == "capability_probe"]
    n_pass = sum(1 for r in regression_results if r["passed"])
    return {
        "run_at": datetime.now(UTC).isoformat(),
        "commit": commit,
        "cases_file": cases_file,
        "cases_version": data.get("version"),
        "summary": {
            "total": len(regression_results),
            "passed": n_pass,
            "failed": len(regression_results) - n_pass,
            "capability_probes": [
                {"id": r["id"], "passed_this_run": r["passed"]} for r in probe_results
            ],
        },
        "results": results,
    }


def write_report(report: dict, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
