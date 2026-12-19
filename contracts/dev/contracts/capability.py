"""能力宣告：元件宣告「我需要什麼」，組裝根依宣告發放。

稽核要回答「哪些元件會寫長期記憶」。如果任何模組 import 一個全域 getter 就拿得到
寫入能力，宣告與實際就脫鉤，只能讀程式碼反推。改成能力注入後，答案是「看誰申請了
這個能力」：沒申請的元件拿不到，漏標在建構期就壞，不是稽核時才發現。

## 為什麼宣告貼在元件上，不貼在節點上

1. 寫入者常常不是節點本身，而是注入節點的物件。同一個共用節點注入不同實作時，
   會不會寫入是注入物的性質，不是節點的靜態性質。
2. 粒度對不上：一次工廠呼叫可能產生整個 flow 的節點，注入無法按節點區分。
"""
from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any, TypeVar


class Capability(str, Enum):
    """可注入的能力。值刻意與 `Checkpoint` 的對應項同字串，方便兩邊對照。"""

    LONG_TERM_MEMORY = "long_term_memory"


_REQUIRED_ATTR = "__required_capabilities__"

_T = TypeVar("_T")


def requires_capability(*capabilities: Capability) -> Callable[[_T], _T]:
    """宣告這個類別需要哪些能力。組裝根據此決定發不發。

    用裝飾器而不是在 `__init__` 裡自己去取：裝飾器讓宣告**在類別定義處可見**，
    griffe 掃得到（同 `@domain_tool` 的形態），而「自己去取」是要消除的那件事。
    """
    def _decorate(cls: _T) -> _T:
        # 動態取值與設值：宣告掛在任意類別上，型別上無法事先宣告這個屬性
        existing = tuple(getattr(cls, _REQUIRED_ATTR, ()))
        setattr(cls, _REQUIRED_ATTR, existing + capabilities)
        return cls
    return _decorate


def required_capabilities(obj: object) -> tuple[Capability, ...]:
    """這個類別／工廠宣告了哪些能力。沒宣告回空 tuple。"""
    return tuple(getattr(obj, _REQUIRED_ATTR, ()))  # 動態取值：沒宣告的物件沒有這個屬性


#: 能力 → 建構子的關鍵字引數名。發放時用這個把能力映到參數。
_CAPABILITY_KWARG = {Capability.LONG_TERM_MEMORY: "fact_store"}


def grant(factory: Callable[..., _T], /, **available: object) -> Callable[..., _T]:
    """包一層工廠：**只把宣告過的能力併進 kwargs**。

    用法（只在組裝根）：

        interceptor = grant(RiskInterceptor.from_config_file,
                            long_term_memory=store)(llm=llm)

    沒宣告的元件拿不到那個引數，所以「拿掉宣告」會在建構期壞掉。若等到第一次寫入
    才壞，要等某一筆會觸發寫入的訊息進來才發現，可能是很久以後。

    `factory` 可以是類別或 classmethod 工廠。宣告讀的是它所屬的類別：
    classmethod 上的 `__self__` 就是類別本身。
    """
    owner = getattr(factory, "__self__", factory)  # 動態取值：任意可呼叫物件不一定有這個 dunder，只用於訊息與識別
    declared = required_capabilities(owner)
    unknown = set(available) - {c.value for c in _CAPABILITY_KWARG}
    if unknown:
        raise RuntimeError(
            f"grant() 收到不認得的能力名 {sorted(unknown)}——"
            f"合法值：{sorted(c.value for c in _CAPABILITY_KWARG)}。"
            "能力名打錯會讓它靜默不被發放，而元件看起來像「沒宣告」。"
        )
    extra = {
        _CAPABILITY_KWARG[cap]: available[cap.value]
        for cap in declared
        if cap.value in available
    }
    missing = [c.value for c in declared if c.value not in available]
    if missing:
        raise RuntimeError(
            f"{getattr(owner, '__name__', owner)} 宣告需要能力 {missing}，"  # 動態取值：任意可呼叫物件不一定有這個 dunder，只用於訊息與識別
            "但組裝根沒有提供。宣告了而拿不到要當場失敗——"
            "靜默跳過就回到「宣告與實際脫鉤」那個狀態。"
        )

    def _construct(*args: Any, **kwargs: Any) -> _T:
        return factory(*args, **{**kwargs, **_record_usage(owner, extra)})

    return _construct


# ── 過度授權偵測 ─────────────────────────────────────────────────────────
#
# 「沒宣告就拿不到」解掉了漏標，沒解掉反過來那一半：宣告了卻從來沒用到，也就是
# 過度授權。這裡只記一個布林「有沒有用過」，第一次取用才翻，成本是一次 `if`。
#
# 不設門檻、只報告不告警：這不是機率性質，而是「這段期間有沒有流量」。低流量期間
# 不取用是正常的，單一行程的「沒用過」什麼都不代表。要判斷過度授權得跨部署累計，
# 那份累計由呼叫端的部署流程保存，不在這個行程內。門檻要等有真實數據算過再訂。
_GRANT_LEDGER: dict[str, bool] = {}


def _record_usage(owner: Any, extra: dict[str, Any]) -> dict[str, Any]:
    """把發放的能力包一層，記下「有沒有真的被取用」。"""
    if not extra:
        return extra
    grantee = getattr(owner, "__name__", str(owner))  # 動態取值：任意可呼叫物件不一定有這個 dunder，只用於訊息與識別
    _GRANT_LEDGER.setdefault(grantee, False)
    return {k: _UsageRecordingProxy(v, grantee) for k, v in extra.items()}


class _UsageRecordingProxy:
    """轉發一切，並在**第一次**屬性被取用時記一筆。

    刻意不盯某個方法名（例如 `append`）：能力的介面會變，寫死方法名會讓「換了
    方法名」悄悄變成「沒有取用」。取用任何屬性就算用過，對「有沒有在用」這個問題
    足夠精確。
    """

    __slots__ = ("_inner", "_grantee")

    def __init__(self, inner: Any, grantee: str):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_grantee", grantee)

    def __getattr__(self, name: str) -> Any:
        _GRANT_LEDGER[object.__getattribute__(self, "_grantee")] = True
        return getattr(object.__getattribute__(self, "_inner"), name)  # 動態取值：代理物件：未知屬性原樣轉交給內層

    def __repr__(self) -> str:        # 不算取用：debug 不該污染量測
        return f"<granted {object.__getattribute__(self, '_inner')!r}>"


def is_granted(obj: object) -> bool:
    """這個物件是不是 `grant()` 發放出去的能力。看型別，不取用它的屬性（取用會記成用過）。"""
    return type(obj) is _UsageRecordingProxy


def grant_usage_report() -> dict[str, bool]:
    """`{grantee: 本行程內有沒有取用過}`。部署流程取它寫進 ledger。

    單一行程的 `False` 不代表過度授權：沒有流量就不會取用。判斷要跨部署累計，
    見本節開頭的說明。
    """
    return dict(_GRANT_LEDGER)
