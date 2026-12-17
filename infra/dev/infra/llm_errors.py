"""LLM 呼叫失敗的分類：把 openai 的例外對到 kit 的錯誤類，業務層不直接認 openai 的型別。

兩種用法：

- `to_inference_error()`：openai 的例外 → `dev.contracts.inference` 的四類（超載、逾時、
  設定錯、一般模型錯誤）。`build_llm()` 造的 OpenAI 相容模型已經在丟出前換好，消費端直接
  `except InferenceOverloaded`。
- `classify_failure()`：舊介面，對到 `LlmFailure`（限流、連不上）。照舊可用。

換出來的例外**同時是**原本的 openai 例外：429 換成的 `InferenceOverloaded` 仍然是
`openai.RateLimitError`，原本 `except openai.RateLimitError` 的程式不必改。

只認 OpenAI 相容 API（含閘道）丟的例外；其他 provider 的例外原樣不動。
"""

from __future__ import annotations

import email.utils
import enum
import time
from collections.abc import Mapping
from typing import Any

import openai

from dev.contracts.inference import (
    InferenceError,
    InferenceMisconfigured,
    InferenceModelError,
    InferenceOverloaded,
    InferenceTimeout,
)

#: 歸成「超載」的狀態碼：閘道滿了回 429，上游暫時不收回 503
OVERLOAD_STATUSES = frozenset({429, 503})

#: 閘道回的設定錯：（狀態碼, 純文字 body 去頭尾空白）。重試不會好，一律不重試。
#: 分辨規則照 infra-kit endpoint-picker README「回應碼」一節（agentgateway v1.7.0 實測的字樣）：
#: 同是 503 純文字，`connection refused`（實例掛了、可重試）不在這裡，照舊歸超載
GATEWAY_MISCONFIG = frozenset({(503, "no backends available"), (404, "route not found")})
#: 閘道的請求時限（`gateway.request_timeout`）到了、上游還沒回標頭：歸逾時，不重試。
#: 其他 504 不知道是誰回的，照舊歸一般模型錯誤
GATEWAY_TIMEOUT = frozenset({(504, "request timeout")})
#: 會出設定錯的狀態碼
MISCONFIG_STATUSES = frozenset(status for status, _ in GATEWAY_MISCONFIG)
#: 要看純文字 body 才分得出類別的狀態碼；回應鉤子只對這幾個讀 body
GATEWAY_TEXT_STATUSES = MISCONFIG_STATUSES | frozenset(status for status, _ in GATEWAY_TIMEOUT)


class LlmFailure(enum.Enum):
    """模型呼叫失敗的種類，呼叫端依此回不同的錯誤文字。"""

    RATE_LIMITED = "rate_limited"  # 429：限流或這把 key 的額度用完
    UNAVAILABLE = "unavailable"  # 連不上、逾時、上游 5xx


def classify_failure(exc: BaseException) -> LlmFailure | None:
    """openai 的例外與 kit 的錯誤類 → `LlmFailure`；不認得的回 `None`。"""
    if isinstance(exc, openai.RateLimitError):
        return LlmFailure.RATE_LIMITED
    # APITimeoutError 是 APIConnectionError 的子類
    if isinstance(exc, openai.APIConnectionError):
        return LlmFailure.UNAVAILABLE
    if isinstance(exc, openai.APIStatusError) and exc.status_code >= 500:
        return LlmFailure.UNAVAILABLE
    # 非同步路徑的時限由 kit 自己中止，丟的逾時不是 openai 的例外
    if isinstance(exc, InferenceOverloaded):
        return LlmFailure.RATE_LIMITED if exc.status_code == 429 else LlmFailure.UNAVAILABLE
    if isinstance(exc, InferenceMisconfigured):
        return LlmFailure.UNAVAILABLE if (exc.status_code or 0) >= 500 else None
    if isinstance(exc, InferenceTimeout):
        return LlmFailure.UNAVAILABLE
    return None


def gateway_misconfig_detail(status_code: int, body: object) -> str | None:
    """閘道回的設定錯 → 閘道原文；不是就回 `None`。`body` 要是純文字（JSON 的 body 不算）。"""
    if not isinstance(body, str):
        return None
    text = body.strip()
    return text if (status_code, text) in GATEWAY_MISCONFIG else None


def is_gateway_timeout(status_code: int, body: object) -> bool:
    """閘道的請求時限到了（504 純文字 `request timeout`）。`body` 要是純文字（JSON 的 body 不算）。"""
    return isinstance(body, str) and (status_code, body.strip()) in GATEWAY_TIMEOUT


def parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
    """`Retry-After`（秒數或 HTTP 日期）與 `retry-after-ms` → 秒數；沒有或看不懂回 `None`。"""
    if not headers:
        return None
    ms = headers.get("retry-after-ms")
    if ms:
        try:
            return max(float(ms) / 1000, 0.0)
        except ValueError:
            pass
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(float(raw), 0.0)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    return max(when.timestamp() - time.time(), 0.0)


_DUAL: dict[tuple[type[InferenceError], type[BaseException]], type[InferenceError]] = {}


def _dual(kit_cls: type[InferenceError], exc: BaseException, **attrs: Any) -> InferenceError:
    """造一個同時是 `kit_cls` 與 `type(exc)` 的例外，帶著 `exc` 的全部欄位。"""
    key = (kit_cls, type(exc))
    cls = _DUAL.get(key)
    if cls is None:
        cls = type(kit_cls.__name__, (kit_cls, type(exc)), {"__module__": __name__, "__qualname__": kit_cls.__name__})
        _DUAL[key] = cls
    new = Exception.__new__(cls)
    new.args = exc.args
    new.__dict__.update(exc.__dict__)
    for name, value in attrs.items():
        setattr(new, name, value)
    return new


def to_inference_error(exc: BaseException) -> InferenceError | None:
    """openai 的例外 → 設定錯、超載、逾時或一般模型錯誤；已經是 kit 的錯誤類就原樣回；其他回 `None`。

    - 閘道的設定錯（`GATEWAY_MISCONFIG`）→ `InferenceMisconfigured`，帶閘道原文。先於超載判斷：
      503 `no backends available` 只差在 body
    - 其他 429、503 → `InferenceOverloaded`，帶 `Retry-After` 的秒數
    - 閘道的請求時限到了（`GATEWAY_TIMEOUT`）、`APITimeoutError` → `InferenceTimeout`
    - 其他 `openai.APIError`（4xx、其他 5xx、連不上）→ `InferenceModelError`
    """
    if isinstance(exc, InferenceError):
        return exc
    if isinstance(exc, openai.APIStatusError):
        # openai 把讀不成 JSON 的 body 存成去頭尾空白的字串
        detail = gateway_misconfig_detail(exc.status_code, exc.body)
        if detail is not None:
            return _dual(InferenceMisconfigured, exc, status_code=exc.status_code, detail=detail)
        if is_gateway_timeout(exc.status_code, exc.body):
            return _dual(InferenceTimeout, exc, status_code=exc.status_code)
    if isinstance(exc, openai.APIStatusError) and exc.status_code in OVERLOAD_STATUSES:
        return _dual(
            InferenceOverloaded,
            exc,
            status_code=exc.status_code,
            retry_after=parse_retry_after(exc.response.headers),
        )
    if isinstance(exc, openai.APITimeoutError):
        return _dual(InferenceTimeout, exc, status_code=None)
    if isinstance(exc, openai.APIError):
        return _dual(InferenceModelError, exc, status_code=getattr(exc, "status_code", None))
    return None
