"""護欄宣告：護欄是一組具名政策，不是一個被注入的物件。

稽核要回答「這個 agent 有哪些防線」。偵測找的是攔截器這一種形態，像同意閘門這種
`interrupt()` 形態的護欄在圖上沒有對應的邊，偵測不到。所以改成宣告：

    宣告   agent 的組裝根宣告它適用哪些政策（`subject_to`）
    執行   每條政策指得出自己的執行點（`enforces`）
    斷言   啟動時檢查宣告的每條政策都有執行點，缺的就拒絕啟動（`assert_satisfied`）

## 政策名用項目自己的 enum

哪些東西算一條政策是項目的決定。項目定義一個 `(str, Enum)`，再用
`GuardrailPolicies` 登記每條政策掛在哪個 rail、執行點怎麼指、引用哪個標準。
登記表是項目持有的物件，kit 不放任何模組層級的登記表。

## 存在性不等於有效性

斷言只回答「宣告的政策指不指得到執行點」。執行點被改壞，它不管。`RULE` 指法的
政策是全稱命題（例如「每個 tool 都要…」），沒有單一載體：`enforces` 不收它，執行期
斷言也不驗。產生器只在護欄政策表列出它的指法，由規則檢查（不變量）負責。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType, ModuleType
from typing import TypeVar

from dev.contracts.standard_ref import LOCAL, Standard


class Rail(str, Enum):
    """護欄的掛點。"""

    INPUT = "input"
    DIALOG = "dialog"
    TOOL_EXECUTION = "tool_execution"
    OUTPUT = "output"


class Locator(str, Enum):
    """執行點的指法。

    `SITE`：有單一載體（攔截器類別、節點函式），`enforces` 貼得上去，啟動時指得到。
    `RULE`：全稱命題，沒有單一載體，由執行期以外的檢查負責。
    """

    SITE = "site"
    RULE = "rule"


@dataclass(frozen=True)
class Policy:
    """一條政策的不變性質。"""

    rail: Rail
    locator: Locator
    standard: Standard = LOCAL


_ENFORCES_ATTR = "__enforces_guardrails__"
_SUBJECT_ATTR = "__subject_guardrails__"
_ASSERTED_ATTR = "__guardrails_asserted__"

_T = TypeVar("_T")


def enforced_guardrails(obj: object) -> tuple[Enum, ...]:
    """這個載體宣告自己是哪些政策的執行點。沒宣告回空 tuple。"""
    return tuple(getattr(obj, _ENFORCES_ATTR, ()))  # 動態取值：自家標記屬性，沒標的載體沒有


def subject_guardrails(obj: object) -> tuple[Enum, ...]:
    """這個組裝根宣告適用哪些政策。沒宣告回空 tuple。"""
    return tuple(getattr(obj, _SUBJECT_ATTR, ()))  # 動態取值：自家標記屬性，沒標的組裝根沒有


def guardrails_asserted(obj: object) -> bool:
    """這個組裝根成功跑過 `assert_satisfied` 嗎。記在組裝根自己身上，不放全域。"""
    return bool(getattr(obj, _ASSERTED_ATTR, False))  # 動態取值：自家標記屬性，沒跑過斷言的沒有


class GuardrailPolicies:
    """項目的政策登記表：`{政策 enum 成員: Policy}`。建立後不可變。"""

    def __init__(self, policies: Mapping[Enum, Policy]) -> None:
        if not policies:
            raise ValueError("GuardrailPolicies 至少要登記一條政策")
        bad = [k for k in policies if not isinstance(k, Enum)]
        if bad:
            raise TypeError(f"政策名必須是 Enum 成員，收到 {bad!r}")
        self._policies = MappingProxyType(dict(policies))

    def policies(self) -> Mapping[Enum, Policy]:
        return self._policies

    def policy(self, guardrail: Enum) -> Policy:
        try:
            return self._policies[guardrail]
        except KeyError:
            raise KeyError(
                f"{guardrail!r} 沒有登記在這份 GuardrailPolicies。"
                "沒登記的政策判斷不了該用 site 還是 rule 解析。"
            ) from None

    def rails_without_policy(self) -> tuple[Rail, ...]:
        """沒有任何政策的 rail，由登記表推導。"""
        covered = {p.rail for p in self._policies.values()}
        return tuple(r for r in Rail if r not in covered)

    def enforces(self, *guardrails: Enum) -> Callable[[_T], _T]:
        """宣告這個載體是某些政策的執行點。`RULE` 指法的政策不准貼。"""
        for g in guardrails:
            if self.policy(g).locator is Locator.RULE:
                raise ValueError(
                    f"{g.value} 的指法是 rule（全稱命題），不能貼在單一載體上。"
                    "貼上去宣告的是「這一個有」，政策要的是「全部都有」。"
                )

        def _decorate(obj: _T) -> _T:
            setattr(obj, _ENFORCES_ATTR, enforced_guardrails(obj) + guardrails)
            return obj

        return _decorate

    def subject_to(self, *guardrails: Enum) -> Callable[[_T], _T]:
        """宣告這個 agent 適用哪些政策。貼在組裝根上。"""
        for g in guardrails:
            self.policy(g)

        def _decorate(obj: _T) -> _T:
            setattr(obj, _SUBJECT_ATTR, subject_guardrails(obj) + guardrails)
            return obj

        return _decorate

    def assert_satisfied(
        self,
        subject: object,
        *,
        objects: Iterable[object] = (),
        modules: Iterable[ModuleType] = (),
        callables: Iterable[object] = (),
    ) -> dict[Enum, tuple[str, ...]]:
        """啟動斷言。回傳 `{政策: 執行點名稱}`；`RULE` 政策的值是空 tuple。

        1. 宣告了但指不到執行點（`SITE` 政策），raise
        2. 有執行點但組裝根沒宣告，raise
        3. `objects` 裡的物件完全沒宣告任何政策，raise：註冊進來的護欄物件必須宣告
        """
        declared = subject_guardrails(subject)
        name = getattr(subject, "__qualname__", repr(subject))  # 動態取值：只用於訊息
        if not declared:
            raise RuntimeError(f"{name} 沒有 subject_to 宣告，無法回答「有哪些防線」")

        sites: dict[Enum, list[str]] = {}
        for module in modules:
            for member_name, member in vars(module).items():
                for g in enforced_guardrails(member):
                    sites.setdefault(g, []).append(f"{module.__name__}.{member_name}")
        for fn in callables:
            for g in enforced_guardrails(fn):
                sites.setdefault(g, []).append(getattr(fn, "__qualname__", repr(fn)))  # 動態取值：只用於訊息
        for obj in objects:
            enforced = enforced_guardrails(obj)
            if not enforced:
                raise RuntimeError(
                    f"{name} 註冊了未宣告護欄的物件 {type(obj).__name__}。"
                    "護欄沒有可扣留的資源，必須在註冊處拒絕未宣告者。"
                )
            for g in enforced:
                sites.setdefault(g, []).append(type(obj).__name__)

        unresolved = sorted(
            g.value for g in declared
            if self.policy(g).locator is Locator.SITE and g not in sites
        )
        if unresolved:
            raise RuntimeError(f"{name} 宣告適用護欄 {unresolved}，但指不到執行點")
        undeclared = sorted(g.value for g in sites if g not in declared)
        if undeclared:
            raise RuntimeError(f"{name} 可達範圍內有護欄執行點卻沒宣告：{undeclared}")

        resolved = {
            g: (() if self.policy(g).locator is Locator.RULE else tuple(sorted(sites[g])))
            for g in declared
        }
        setattr(subject, _ASSERTED_ATTR, True)
        return resolved
