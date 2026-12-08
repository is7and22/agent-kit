"""工具存取宣告：節點要哪些工具（宣告），組裝根實際給了哪些（授予）。

稽核要回答「這個節點會呼叫哪些工具」。從程式碼找 `<tool>.ainvoke(...)` 會漏：呼叫
隔一層 helper 就看不到，而「找不到」與「沒有」長得一樣。改成宣告加注入：

    宣告   `@requires_tools(Key.A, Key.B)` 貼在節點工廠上
    授予   組裝根 `grant_tools(factory, available=...)` 只把宣告過的鍵傳進 `tools`
    讀出   產出的節點函式被戳上 `__granted_tools__`，產生器讀它

沒宣告就拿不到，宣告了拿不到在組裝期就 raise，所以讀出的授予清單是接線的事實，
不是推測。

## 鍵用項目自己的 enum

哪些 tool 可以被注入是項目的架構決定，kit 不列舉。項目定義一個 `(str, Enum)`，
值就是 tool 名稱；鍵打錯字是 `AttributeError`，不是靜默不匹配。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import Enum
from typing import Any, TypeVar

_REQUIRED_ATTR = "__required_tools__"
_GRANTED_ATTR = "__granted_tools__"

_T = TypeVar("_T")


def requires_tools(*keys: Enum) -> Callable[[_T], _T]:
    """宣告這個節點工廠需要哪些 tool。貼在工廠上，不是產出的節點函式上。"""
    bad = [k for k in keys if not isinstance(k, Enum)]
    if bad:
        raise TypeError(f"requires_tools 只收項目定義的 Enum 成員，收到 {bad!r}")

    def _decorate(obj: _T) -> _T:
        existing = tuple(getattr(obj, _REQUIRED_ATTR, ()))  # 動態取值：自家標記屬性，沒標的工廠沒有
        setattr(obj, _REQUIRED_ATTR, existing + keys)
        return obj

    return _decorate


def required_tools(obj: object) -> tuple[Enum, ...]:
    """這個工廠宣告需要哪些 tool。沒宣告回空 tuple。"""
    return tuple(getattr(obj, _REQUIRED_ATTR, ()))  # 動態取值：自家標記屬性，沒標的工廠沒有


def granted_tools(obj: object) -> tuple[Enum, ...]:
    """組裝根實際遞給這個節點函式的 tool。沒有回空 tuple。"""
    return tuple(getattr(obj, _GRANTED_ATTR, ()))  # 動態取值：自家標記屬性，沒授予的節點沒有


def grant_tools(
    factory: Callable[..., _T], /, available: Mapping[Enum, Callable[..., object]]
) -> Callable[..., _T]:
    """包一層節點工廠：只把宣告過的 tool 以 `tools={鍵: 可呼叫物件}` 傳進去。

    用法（只在組裝根）：

        node = grant_tools(make_submit_node, available=TOOLS)()

    宣告了卻沒提供，當場 raise。回傳的節點函式戳上 `__granted_tools__`：編譯後的圖
    拿到的是節點函式，產生器只看得到它。
    """
    bad = [k for k in available if not isinstance(k, Enum)]
    if bad:
        raise TypeError(
            f"grant_tools(available=…) 的鍵必須是 Enum 成員，收到 {bad!r}。"
            "字串鍵打錯時會靜默不被發放，節點看起來像「沒宣告」。"
        )
    declared = required_tools(factory)
    missing = [k.value for k in declared if k not in available]
    if missing:
        raise RuntimeError(
            f"{getattr(factory, '__name__', factory)} 宣告需要 tool {missing}，"  # 動態取值：只用於訊息
            "但組裝根沒有提供。宣告了而拿不到要當場失敗。"
        )
    subset = {k: available[k] for k in declared}

    def _construct(*args: Any, **kwargs: Any) -> _T:
        node = factory(*args, **{**kwargs, "tools": subset})
        setattr(node, _GRANTED_ATTR, tuple(declared))
        return node

    return _construct
