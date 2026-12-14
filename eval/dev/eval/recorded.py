"""讀「已收」的評估案例：從對話紀錄轉成既有的案例格式來跑。

對話紀錄裡被人確認、狀態為「已收」的案例，由 `RecordedCaseSource` 提供（`dev.record`
的 `RecordStore.accepted_cases` 就是一種）。這裡只認純 dict，不 import `dev.record`：
`dev.eval` 是葉節點。

    data = await load_recorded_cases(store, agent="assistant")
    report = await run_cases(data, adapter, cases_file="recorded")

## 轉出來的案例長什麼樣

| 案例欄位 | 來源 |
|---|---|
| `id` | `recorded-<case_id>` |
| `input.turns` | 一輪：當初使用者問的那句 |
| `expected_output` | 確認人寫的 `expected_output`，格式同手寫案例 |
| `metadata.bucket` | `recorded` |
| `metadata.reference_answer` | 確認人寫的正解原文，給人讀，比對不用 |
| `metadata.recorded_answer` | 當初 agent 的回答 |
| `metadata.source` | 來源回答 id、agent、trace id、版本、確認人與他當下的角色、確認時間 |

只帶出問題的那一輪，不帶同一段對話前面的幾輪。要前文的案例，確認人在 `expected_output`
之外另寫手寫案例。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

RECORDED_BUCKET = "recorded"
RECORDED_VERSION = "recorded"

_REQUIRED = ("case_id", "answer_id", "question", "expected_output")
_SOURCE_KEYS = (
    "case_id",
    "revision_id",
    "answer_id",
    "agent",
    "trace_id",
    "graph_version",
    "prompt_version",
    "confirmed_by",
    "confirmed_role",
    "confirmed_at",
)
_TITLE_LEN = 40


class RecordedCaseSource(Protocol):
    async def accepted_cases(self, *, agent: str | None = None) -> Sequence[Mapping[str, Any]]:
        """目前狀態為「已收」的案例，每筆至少有 `case_id`、`answer_id`、`question`、`expected_output`。"""
        ...


def to_eval_case(row: Mapping[str, Any]) -> dict[str, Any]:
    """一筆已收案例 → `run_cases` 吃的案例 dict。缺必要欄位丟 `ValueError`。"""
    missing = [k for k in _REQUIRED if row.get(k) in (None, "")]
    if missing:
        raise ValueError(f"已收案例缺欄位 {missing}：case_id={row.get('case_id')!r}")
    expected = row["expected_output"]
    if not isinstance(expected, Mapping):
        raise ValueError(f"expected_output 要是 dict：case_id={row['case_id']!r}")
    question = str(row["question"])
    return {
        "id": f"recorded-{row['case_id']}",
        "input": {"turns": [{"role": "user", "content": question}]},
        "expected_output": dict(expected),
        "metadata": {
            "title": question[:_TITLE_LEN],
            "bucket": RECORDED_BUCKET,
            "reference_answer": row.get("reference_answer"),
            "recorded_answer": row.get("answer"),
            "source": {k: row.get(k) for k in _SOURCE_KEYS},
        },
    }


async def load_recorded_cases(source: RecordedCaseSource, *, agent: str | None = None) -> dict[str, Any]:
    """讀已收案例，回傳與 `cases.v{n}.json` 同形狀的 `{"version", "items"}`。"""
    rows = await source.accepted_cases(agent=agent)
    return {"version": RECORDED_VERSION, "items": [to_eval_case(r) for r in rows]}
