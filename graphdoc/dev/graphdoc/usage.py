"""節點用到什麼：從節點掛的物件往下看，找模型、提示詞、工具節點與對外資料流宣告。

只看執行期物件（閉包、模組全域、屬性）與 bytecode 裡引用了哪些名字，不讀原始碼、不呼叫任何東西。
看得到的證據：

| 找到 | 算什麼 |
|---|---|
| `Prompt`、`RenderedPrompt`，或內容等於登記提示詞的字串 | 用了那份提示詞，也就是用了模型 |
| `PromptLibrary`，而函式裡寫了它底下某支提示詞的名稱 | 同上 |
| LangChain 的模型物件 | 用了模型（看不出是哪份提示詞），以及它有沒有帶護欄層 |
| `ToolNode` | 用了工具 |
| `langgraph.types.interrupt` | 會停下來等人（引用了，不保證每條路都會呼叫到） |
| `grant()` 發放的能力物件 | 拿到了能力 |
| 物件類別或模組上的 `EXTERNAL_DATA_FLOWS` | 對外資料流（`ExternalDataFlow`） |

只往 kit 與項目自己的套件裡走；LangChain 等框架的函式只看閉包裡收了什麼，不看內部。找不到證據不代表沒有用，
所以結果只拿來證明「有」，「沒有」要靠宣告。
"""
from __future__ import annotations

import dis
import functools
import inspect
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from types import CodeType, FunctionType, MemberDescriptorType, MethodType, ModuleType
from typing import Any

from langchain_core.language_models import BaseLanguageModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable, RunnableBinding, RunnableParallel, RunnableSequence, RunnableWithFallbacks
from langchain_core.tools import BaseTool
from langgraph.prebuilt import ToolNode
from langgraph.pregel import Pregel
from langgraph.types import interrupt

from dev.contracts.capability import is_granted
from dev.contracts.external_call import ExternalDataFlow
from dev.contracts.model_guard import GUARD_ATTR, guard_parts
from dev.prompts import Prompt, PromptLibrary, RenderedPrompt

_GLOBAL_OPS = frozenset({"LOAD_GLOBAL", "LOAD_NAME"})
_ATTR_OPS = frozenset({"LOAD_ATTR", "LOAD_METHOD", "LOAD_SUPER_ATTR"})
_FLOWS_ATTR = "EXTERNAL_DATA_FLOWS"


@dataclass
class Usage:
    model: bool = False
    tools: bool = False
    interrupts: bool = False
    granted: bool = False
    guards: list[tuple[str, ...]] = field(default_factory=list)   # 每個看到的模型物件掛了哪幾樣護欄，沒帶是 ()
    prompts: set[str] = field(default_factory=set)
    flows: list[ExternalDataFlow] = field(default_factory=list)


@dataclass(frozen=True)
class _Names:
    """一個函式（含裡面定義的函式）引用的名字。"""

    globals: frozenset[str]
    attrs: tuple[str, ...]
    texts: frozenset[str]


_NO_NAMES = _Names(frozenset(), (), frozenset())


def package_of(obj: Any) -> str:
    """物件（或它的類別）所在的最上層套件名。"""
    module = getattr(obj, "__module__", None) or type(obj).__module__  # 動態取值：任意物件不一定有這個 dunder
    return str(module).partition(".")[0]


def _codes(code: CodeType) -> Iterator[CodeType]:
    yield code
    for const in code.co_consts:
        if isinstance(const, CodeType):
            yield from _codes(const)


def _names(code: CodeType) -> _Names:
    found_globals: set[str] = set()
    attrs: dict[str, None] = {}
    texts: set[str] = set()
    for part in _codes(code):
        texts |= {c for c in part.co_consts if isinstance(c, str)}
        for op in dis.get_instructions(part):
            if op.opname in _GLOBAL_OPS:
                found_globals.add(str(op.argval))
            elif op.opname in _ATTR_OPS:
                attrs[str(op.argval)] = None
    return _Names(frozenset(found_globals), tuple(attrs), frozenset(texts))


def _cells(fn: FunctionType) -> Iterator[Any]:
    for cell in fn.__closure__ or ():
        try:
            yield cell.cell_contents
        except ValueError:   # 還沒賦值的閉包變數
            continue


class _Reader:
    def __init__(self, prompt_texts: Mapping[str, str], packages: frozenset[str]) -> None:
        self.prompt_texts = prompt_texts
        self.packages = packages
        self.usage = Usage()
        self._seen: set[tuple[int, ...]] = set()
        self._alive: list[Any] = []   # 看過的物件留著參考，id 才不會被回收後重用

    def _first_visit(self, *parts: Any) -> bool:
        key = tuple(id(p) for p in parts)
        if key in self._seen:
            return False
        self._seen.add(key)
        self._alive.extend(parts)
        return True

    def _prompt(self, name: str) -> None:
        self.usage.prompts.add(name)
        self.usage.model = True

    def _flows(self, declared: object) -> None:
        for flow in declared if isinstance(declared, (tuple, list)) else ():
            if isinstance(flow, ExternalDataFlow) and flow not in self.usage.flows:
                self.usage.flows.append(flow)

    def function(self, fn: FunctionType, owner: Any = None) -> None:
        if not self._first_visit(fn, owner):
            return
        if package_of(fn) not in self.packages:
            # 框架的函式只看閉包裡收了什麼：create_agent 把模型與 middleware 的 hook 收在這裡
            for value in _cells(fn):
                if not isinstance(value, ToolNode):   # 模型節點也收著它，只為了把工具綁給模型，不執行
                    self.value(value, _NO_NAMES)
            # 框架物件的方法（例：摘要用的 middleware）看它手上有沒有模型
            held = [owner, *getattr(owner, "__dict__", {}).values()]  # 動態取值：有 __slots__ 的物件沒有
            for value in held:
                if isinstance(value, Runnable) and not isinstance(value, (ToolNode, BaseTool, Pregel)):
                    self.value(value, _NO_NAMES)
            return
        self._flows(fn.__globals__.get(_FLOWS_ATTR))
        names = _names(fn.__code__)
        values = [*_cells(fn), *(fn.__defaults__ or ()), *(fn.__kwdefaults__ or {}).values()]
        values += [fn.__globals__[n] for n in sorted(names.globals) if n in fn.__globals__]
        if owner is not None:
            values.append(owner)
        for value in values:
            self.value(value, names)

    def value(self, value: Any, names: _Names) -> None:
        """`names` 是引用這個值的函式用到的名字：物件只看那個函式碰得到的屬性。"""
        if value is interrupt:
            self.usage.interrupts = True
        elif is_granted(value):
            self.usage.granted = True
        elif isinstance(value, str):
            if value in self.prompt_texts:
                self._prompt(self.prompt_texts[value])
        elif isinstance(value, (Prompt, RenderedPrompt)):
            self._prompt(value.name)
        elif isinstance(value, PromptLibrary):
            for name in sorted(names.texts & set(value.names())):
                self._prompt(name)
        elif isinstance(value, BaseMessage):
            self.value(value.content, names)
        elif isinstance(value, BaseLanguageModel):
            self.usage.model = True
            self.usage.guards.append(guard_parts(value))
        elif isinstance(value, ToolNode):
            self.usage.tools = True
        elif isinstance(value, (BaseTool, type)) or value is None:
            return
        elif isinstance(value, MethodType):
            if isinstance(value.__func__, FunctionType):
                self.function(value.__func__, value.__self__)
        elif isinstance(value, FunctionType):
            self.function(value)
        elif self._first_visit(value, names):
            self._container(value, names)

    def _container(self, value: Any, names: _Names) -> None:
        if isinstance(value, functools.partial):
            parts = [value.func, *value.args, *value.keywords.values()]
        elif isinstance(value, RunnableBinding):
            parts = [value.bound]
        elif isinstance(value, RunnableSequence):
            parts = list(value.steps)
        elif isinstance(value, RunnableParallel):
            parts = list(value.steps__.values())
        elif isinstance(value, RunnableWithFallbacks):
            parts = [value.runnable, *value.fallbacks]
        elif isinstance(value, Pregel):
            parts = [n.bound for n in value.nodes.values()]
        elif isinstance(value, Mapping):
            parts = list(value.values())
        elif isinstance(value, (list, tuple)):
            parts = list(value)
        elif isinstance(value, ModuleType):
            own = value.__name__.partition(".")[0] in self.packages
            parts = [vars(value)[a] for a in names.attrs if a in vars(value)] if own else []
        elif package_of(type(value)) in self.packages:
            self._instance(value, names)
            return
        else:   # LangGraph 的 RunnableCallable 包著節點函式
            parts = [getattr(value, "afunc", None), getattr(value, "func", None)]  # 動態取值：RunnableCallable 才有
        for part in parts:
            self.value(part, names)

    def _instance(self, value: Any, names: _Names) -> None:
        self._flows(inspect.getattr_static(value, _FLOWS_ATTR, None))
        roles_guard = inspect.getattr_static(value, GUARD_ATTR, None)   # `LlmRoles`：模型呼叫時才取
        if isinstance(roles_guard, tuple):
            self.usage.guards.append(roles_guard)
        for attr in (*names.attrs, "__call__"):
            found = inspect.getattr_static(value, attr, None)   # 不觸發 property 與 __getattr__
            if isinstance(found, (staticmethod, classmethod)):
                found = found.__func__
            elif isinstance(found, property):
                found = found.fget
            elif isinstance(found, MemberDescriptorType):   # __slots__ 的欄位，讀它沒有副作用
                try:
                    found = found.__get__(value, type(value))
                except AttributeError:   # 還沒賦值的 slot
                    continue
            if isinstance(found, FunctionType):
                self.function(found, value)
            else:
                self.value(found, names)


def read_usage(runnable: Any, prompt_texts: Mapping[str, str], packages: frozenset[str]) -> Usage:
    """一個圖節點掛的物件用到什麼。`prompt_texts` 是 `{登記的提示詞原文: 名稱}`，`packages` 是
    可以往裡面看的最上層套件名。"""
    reader = _Reader(prompt_texts, packages)
    reader.value(runnable, _NO_NAMES)
    return reader.usage
