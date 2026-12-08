"""LLM 呼叫失敗的分類：把 openai 的例外對到 `LlmFailure`，業務層不直接認 openai 的型別。

只認 OpenAI 相容 API（含閘道）丟的例外；其他 provider 的例外回 `None`，照一般錯誤處理。
"""

from __future__ import annotations

import enum

import openai


class LlmFailure(enum.Enum):
    """模型呼叫失敗的種類，呼叫端依此回不同的錯誤文字。"""

    RATE_LIMITED = "rate_limited"  # 429：限流或這把 key 的額度用完
    UNAVAILABLE = "unavailable"  # 連不上、逾時、上游 5xx


def classify_failure(exc: BaseException) -> LlmFailure | None:
    """openai 的例外 → `LlmFailure`；不認得的回 `None`。"""
    if isinstance(exc, openai.RateLimitError):
        return LlmFailure.RATE_LIMITED
    # APITimeoutError 是 APIConnectionError 的子類
    if isinstance(exc, openai.APIConnectionError):
        return LlmFailure.UNAVAILABLE
    if isinstance(exc, openai.APIStatusError) and exc.status_code >= 500:
        return LlmFailure.UNAVAILABLE
    return None
