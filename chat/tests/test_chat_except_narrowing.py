"""兩處例外收窄：只接預期的那一種，其餘照樣往上丟。"""
from __future__ import annotations

import pytest

from dev.chat.intent_classifier import _cosine
from dev.chat.intent_router import _parse_tool_output


# ── _parse_tool_output：只有「不是 JSON」退化成 raw ──────────────────────────

def test_non_json_tool_output_becomes_raw():
    assert _parse_tool_output("not json") == {"raw": "not json"}


def test_tool_output_programming_error_is_not_swallowed():
    class _Boom:
        @property
        def content(self):
            raise RuntimeError("非預期")
    with pytest.raises(RuntimeError):
        _parse_tool_output(_Boom())


# ── _cosine：維度不同要被發現，不靜默截斷 ──────────────────────────────────────

def test_cosine_same_dimension_still_works():
    assert _cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)


def test_cosine_dimension_mismatch_raises_instead_of_truncating():
    # 截斷照算的話 [1,0,1] 對 [1,0] 會得到一個看似正常的分數（0.707）
    with pytest.raises(ValueError, match="維度不同"):
        _cosine([1.0, 0.0, 1.0], [1.0, 0.0])
