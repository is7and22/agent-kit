"""agent 自訂明細（`submit_record_part(detail=)`）：交出時驗、合併規則。寫入到讀回在 `tests/test_record_detail_end_to_end.py`。"""

from __future__ import annotations

from typing import Any

import pytest

from dev.chat.record_part import collect_record_part, submit_record_part


def test_last_detail_replaces_whole_object_and_is_copied() -> None:
    mine: dict[str, Any] = {"items": [1]}
    with collect_record_part() as bucket:
        submit_record_part(detail={"old": True})
        submit_record_part(detail=mine)
        submit_record_part(question="別的欄位不影響明細")
        mine["items"].append(2)
    assert bucket.part.detail == {"items": [1]}


def test_not_submitted_is_none() -> None:
    with collect_record_part() as bucket:
        submit_record_part(question="q")
    assert bucket.part.detail is None


@pytest.mark.parametrize(
    ("detail", "error"),
    [
        ([1], TypeError),
        ("文字", TypeError),
        ({"x": object()}, TypeError),
        ({"x": float("nan")}, ValueError),
        ({"x": float("inf")}, ValueError),
        ({"x": "a\x00b"}, ValueError),
        ({"x": "\ud800"}, ValueError),
    ],
)
def test_invalid_detail_raises_at_submit(detail: Any, error: type[Exception]) -> None:
    """會紅：到寫入才失敗，整筆紀錄不見。沒接紀錄時也一樣丟。"""
    with pytest.raises(error, match="detail"):
        submit_record_part(detail=detail)
