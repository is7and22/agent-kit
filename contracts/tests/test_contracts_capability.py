"""能力注入：沒宣告就拿不到，而且在建構期就壞。

漏標若等到寫入期才壞，要等某一筆會觸發寫入的訊息進來才發現。建構期壞則是啟動就壞。
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from dev.contracts import capability
from dev.contracts.capability import (
    _GRANT_LEDGER,
    Capability,
    grant,
    grant_usage_report,
    required_capabilities,
    requires_capability,
)


class _Writer:
    def __init__(self, *, fact_store: object = None, other: object = None) -> None:
        self.fact_store = fact_store
        self.other = other


def _declared(name: str = "W") -> type[_Writer]:
    return requires_capability(Capability.LONG_TERM_MEMORY)(type(name, (_Writer,), {}))


@pytest.fixture(autouse=True)
def _clean_ledger() -> Iterator[None]:
    _GRANT_LEDGER.clear()
    yield
    _GRANT_LEDGER.clear()


def test_declared_component_receives_capability() -> None:
    """發放的是轉發一切的代理，所以驗行為不驗身分。"""

    class _Store:
        marker = "the-real-store"

    built = grant(_declared(), long_term_memory=_Store())(other=1)
    assert built.fact_store is not None
    assert built.fact_store.marker == "the-real-store", "代理沒有把屬性轉發下去"
    assert built.other == 1


def test_undeclared_component_does_not_receive() -> None:
    plain = type("W", (_Writer,), {})
    built = grant(plain, long_term_memory=object())(other=1)
    assert built.fact_store is None, "沒宣告卻拿到了能力"


def test_declaration_on_constructor_without_param_fails_at_build_time() -> None:
    """宣告了能力、建構子卻不收那個引數，要在建構時 TypeError。"""

    class _NoStoreParam:
        def __init__(self, *, other: object = None) -> None:
            self.other = other

    declared = requires_capability(Capability.LONG_TERM_MEMORY)(_NoStoreParam)
    with pytest.raises(TypeError):
        grant(declared, long_term_memory=object())(other=1)


def test_declared_but_not_provided_fails() -> None:
    """宣告了卻拿不到要當場 raise，靜默跳過就回到宣告與實際脫鉤。"""
    with pytest.raises(RuntimeError, match="宣告需要能力"):
        grant(_declared())(other=1)


def test_misspelled_capability_name_fails() -> None:
    """打錯的能力名會靜默不被發放，元件看起來像「沒宣告」。"""
    with pytest.raises(RuntimeError, match="不認得的能力名"):
        grant(_declared(), long_term_memry=object())  # 故意拼錯


def test_classmethod_factory_reads_owner_declaration() -> None:
    """classmethod 工廠的宣告讀它所屬的類別（`__self__`）。"""

    @requires_capability(Capability.LONG_TERM_MEMORY)
    class _Built(_Writer):
        @classmethod
        def create(cls, **kwargs: object) -> _Built:
            return cls(**kwargs)  # type: ignore[arg-type]

    assert required_capabilities(_Built) == (Capability.LONG_TERM_MEMORY,)
    built = grant(_Built.create, long_term_memory=object())()
    assert built.fact_store is not None


def test_granted_but_unused_is_reported() -> None:
    grant(_declared("NeverUses"), long_term_memory=object())(other=1)
    assert grant_usage_report() == {"NeverUses": False}


def test_flag_flips_on_first_use() -> None:
    class _Store:
        def append(self) -> str:
            return "written"

    built = grant(_declared("Uses"), long_term_memory=_Store())(other=1)
    assert grant_usage_report() == {"Uses": False}, "還沒取用就被記成用過了"
    assert built.fact_store.append() == "written"
    assert grant_usage_report() == {"Uses": True}


def test_repr_does_not_count_as_use() -> None:
    """debug 不該污染量測。"""
    built = grant(_declared("OnlyRepr"), long_term_memory=object())(other=1)
    repr(built.fact_store)
    assert grant_usage_report() == {"OnlyRepr": False}


def test_proxy_does_not_watch_a_fixed_method_name() -> None:
    """取用任何屬性都算用過，不只盯 `append`。"""

    class _Store:
        def write_through(self) -> str:
            return "ok"

    built = grant(_declared("RenamedApi"), long_term_memory=_Store())(other=1)
    built.fact_store.write_through()
    assert grant_usage_report() == {"RenamedApi": True}


def test_no_threshold_constant_in_first_version() -> None:
    """過度授權只報告不告警：門檻要等有真實數據算過再訂，模組裡不該有門檻常數。"""
    src = Path(capability.__file__).read_text(encoding="utf-8")
    code = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines())
    assert not re.search(r"_THRESHOLD\s*=|_MAX_\w*\s*=\s*\d", code)
