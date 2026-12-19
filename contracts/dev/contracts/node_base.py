"""節點的基底類別：讓「有沒有做」由繼承保證，不靠節點自己貼宣告。

LangGraph 的節點可以是有 `__call__` 的物件：`builder.add_node("collect", Collect())`。
節點繼承基底類別、沒寫完抽象方法就建不出物件；產生器用 `isinstance` 判定，不讀 `@implements`。

繼承只保證「有接上」。`extract` 回空 dict 一樣建得出來，做得對不對要由測試與評估印證。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, ClassVar

#: 這兩個是語言與 functools 自己放的，不是節點宣告
_NOT_MARKERS = frozenset({"__wrapped__", "__isabstractmethod__"})


class NodeBase(ABC):
    """節點物件的基底。項目要自己的介面時繼承它，再加上自己的抽象方法。

    節點宣告（`@node_io`、`@text_reply_node`…）貼在 `__call__` 上，讀宣告的程式看的是節點物件，
    所以物件上找不到的 `__x__` 屬性改到自己這個類別的 `__call__` 上找。子類別覆寫 `__call__` 就要
    重新宣告，不沿用父類別的。
    """

    if not TYPE_CHECKING:   # 型別檢查器看到 __getattr__ 就不再抓拼錯的屬性名
        def __getattr__(self, name: str) -> object:
            if name.startswith("__") and name.endswith("__") and name not in _NOT_MARKERS:
                marks = vars(type(self).__call__)
                if name in marks:
                    return marks[name]
            raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    # state 的型別由項目的圖決定，kit 不知道
    @abstractmethod
    async def __call__(self, state: Any) -> Mapping[str, object]: ...


class EntityExtractor(NodeBase):
    """實體抽取節點：`extracts` 寫負責產出 state 的哪幾個欄位，`extract` 回這些欄位的值。

    `extract` 回了沒列在 `extracts` 的欄位就丟 `ValueError`。"""

    extracts: ClassVar[tuple[str, ...]] = ()

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if "extract" in cls.__dict__ and not cls.extracts:
            raise ValueError(f"{cls.__qualname__} 沒有寫 extracts：要指名產出 state 的哪幾個欄位")

    @abstractmethod
    async def extract(self, state: Any) -> Mapping[str, object]: ...

    async def __call__(self, state: Any) -> Mapping[str, object]:
        found = dict(await self.extract(state))
        extra = sorted(set(found) - set(self.extracts))
        if extra:
            raise ValueError(f"{type(self).__qualname__} 回了 extracts 沒列的欄位 {extra}")
        return found
