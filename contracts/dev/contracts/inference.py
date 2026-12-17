"""推論呼叫的優先序、時限與錯誤類：消費端宣告，LLM 轉接層讀。

閘道滿了會對「可丟」的請求回 429。消費端在圖、節點或單次呼叫宣告優先序與時限，
越內層越優先；轉接層（`dev.infra.llm_policy`）每次送出前讀目前生效的宣告，加
`x-inference-priority` header、把模型呼叫的 timeout 壓在時限內。

宣告經 `ContextVar` 往下傳：圖的 `ainvoke` 包在 `call_policy()` 裡，圖內每個節點、
每次模型呼叫都看得到；節點用 `with_call_policy()` 包，只影響那個節點。

    with call_policy(priority=InferencePriority.SHEDDABLE, timeout_s=30):
        await graph.ainvoke(state, config)

    builder.add_node("answer", with_call_policy(answer, priority="critical", timeout_s=10))

時限是「絕對的截止時刻」，不是各層各算各的秒數：內層的時限取「自己的秒數」與
「外層剩下的時間」較小者，所以最後一個節點不會超過整張圖的上限。

本模組只放宣告與錯誤類，不碰網路；跟 provider 無關，`dev.chat` 也能 import。
"""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar

#: 跨 repo 約定的 header 名；閘道依它決定超載時先丟誰。不得各自改名
PRIORITY_HEADER = "x-inference-priority"


class InferencePriority(StrEnum):
    """`x-inference-priority` 的值。沒宣告就不帶 header，閘道當 `standard` 或依呼叫來源對應。"""

    CRITICAL = "critical"
    STANDARD = "standard"
    SHEDDABLE = "sheddable"


@dataclass(frozen=True)
class CallPolicy:
    """目前生效的宣告。`deadline` 是 `time.monotonic()` 的絕對時刻，`None` 是不限。"""

    priority: InferencePriority | None = None
    deadline: float | None = None

    def remaining(self) -> float | None:
        """離時限還剩幾秒；不限時回 `None`，已過回 0 或負數。"""
        if self.deadline is None:
            return None
        return self.deadline - time.monotonic()


_POLICY: ContextVar[CallPolicy] = ContextVar("inference_call_policy", default=CallPolicy())


def current_call_policy() -> CallPolicy:
    """轉接層每次送出前讀這個。"""
    return _POLICY.get()


def _priority(value: InferencePriority | str | None) -> InferencePriority | None:
    if value is None:
        return None
    try:
        return InferencePriority(value)
    except ValueError:
        raise ValueError(f"priority 要是 {[p.value for p in InferencePriority]} 之一，收到 {value!r}") from None


def _check_timeout(timeout_s: float | None) -> None:
    if timeout_s is not None and not timeout_s > 0:
        raise ValueError(f"timeout_s 必須為正數（秒），收到 {timeout_s!r}")


@contextmanager
def call_policy(
    *,
    priority: InferencePriority | str | None = None,
    timeout_s: float | None = None,
) -> Iterator[CallPolicy]:
    """在這個範圍內宣告優先序與時限。可以巢狀，內層優先。

    - `priority`：給了就蓋掉外層的；不給沿用外層
    - `timeout_s`：從進入範圍起算的秒數。實際截止時刻取它與外層截止時刻較早的那個
    """
    level = _priority(priority)
    _check_timeout(timeout_s)
    outer = _POLICY.get()
    deadline = outer.deadline
    if timeout_s is not None:
        mine = time.monotonic() + timeout_s
        deadline = mine if deadline is None else min(deadline, mine)
    policy = CallPolicy(priority=level or outer.priority, deadline=deadline)
    token = _POLICY.set(policy)
    try:
        yield policy
    finally:
        _POLICY.reset(token)


F = TypeVar("F", bound=Callable[..., Any])


def with_call_policy(
    node: F,
    *,
    priority: InferencePriority | str | None = None,
    timeout_s: float | None = None,
) -> F:
    """把節點函式包進 `call_policy()`：每次執行這個節點時生效，時限從節點開始算。

    同步與 async 函式都收；回傳的包裝保留原函式的簽名（LangGraph 依簽名決定要不要傳
    `config`）與屬性（節點宣告的標記照樣讀得到）。
    """
    _priority(priority)
    _check_timeout(timeout_s)
    if not callable(node):
        raise TypeError(f"with_call_policy 只包函式，收到 {type(node).__name__}")

    if inspect.iscoroutinefunction(node) or inspect.iscoroutinefunction(getattr(node, "__call__", None)):

        @functools.wraps(node)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            with call_policy(priority=priority, timeout_s=timeout_s):
                return await node(*args, **kwargs)

        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(node)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with call_policy(priority=priority, timeout_s=timeout_s):
            return node(*args, **kwargs)

    return wrapper  # type: ignore[return-value]


# ── 錯誤類 ───────────────────────────────────────────────────────────
#
# 四類分開，因為消費端該做的事不同：超載是閘道叫你晚點再來（照 `retry_after` 退，
# 或降級回覆）；逾時是自己訂的上限到了（不該立刻重試，重試只會再撞同一個上限）；
# 設定錯是部署設定對不上，重試不會好，要通知維運；一般模型錯誤照原本的錯誤處理。


class InferenceError(Exception):
    """模型呼叫失敗。`status_code` 是上游回的 HTTP 狀態碼，沒有就是 `None`。"""

    status_code: int | None = None

    def __init__(self, message: str = "", *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class InferenceOverloaded(InferenceError):
    """閘道或上游超載（429、503；閘道設定錯除外）。`retry_after` 是回應 `Retry-After` 的秒數，沒帶就是 `None`。

    kit 預設不自動重試這一類：超載時重試只會把排隊拉更長。
    """

    retry_after: float | None = None

    def __init__(self, message: str = "", *, status_code: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after


class InferenceTimeout(InferenceError):
    """呼叫超過時限，不要立刻重試。

    兩種來源：kit 自己的時限（節點、整張圖或 LLM 設定的 timeout，進行中的連線已關閉，
    `status_code` 是 `None`）；閘道的請求時限到了（504 純文字 `request timeout`，`status_code` 是 504）。
    kit 一律不自動重試這一類。
    """


class InferenceModelError(InferenceError):
    """其他模型呼叫錯誤：4xx、503 以外的 5xx、連不上。

    不含閘道設定錯（歸 `InferenceMisconfigured`）與閘道 504 `request timeout`（歸 `InferenceTimeout`）。
    """


class InferenceMisconfigured(InferenceError):
    """閘道回的設定錯（例：503 `no backends available`、404 `route not found`）。

    只認這兩種純文字 body；同是閘道純文字的 503 `connection refused` 歸 `InferenceOverloaded`、
    504 `request timeout` 歸 `InferenceTimeout`。部署設定對不上，重試不會好：立即失敗，通知維運。
    kit 一律不重試，`retry_overloaded` 也不改變。`detail` 是閘道回的原文（去頭尾空白）。
    """

    detail: str = ""

    def __init__(self, message: str = "", *, status_code: int | None = None, detail: str = "") -> None:
        super().__init__(message, status_code=status_code)
        self.detail = detail
