"""`namespaced_thread_id` 的格式是相容性契約。

格式或雜湊算法改一點，既有 checkpoint 裡的對話就讀不到，而且不會報錯。下面三組
期望值是抽出本套件之前、原實作算出來的結果，逐字固定在這裡。
"""

from __future__ import annotations

import pytest

from dev.chat.agui import namespaced_thread_id

GOLDEN = [
    (("demo", "tenant-1", "user-1", "conv-1"), "demo:tenant-1:user-1:36524fd8f6747fc2"),
    (
        ("agent-x", "0c9f3e2a-1111-4222-8333-944455556666", "u:42", "thread:with:colons"),
        "agent-x:0c9f3e2a-1111-4222-8333-944455556666:u:42:0afc4ec46fb19b3d",
    ),
    (("a", "root.t1", "用户七", "對話 🙂 / long " + "x" * 200), "a:root.t1:用户七:67bbc9d229c0b587"),
]


@pytest.mark.parametrize(("args", "expected"), GOLDEN)
def test_matches_previous_implementation(args: tuple[str, str, str, str], expected: str) -> None:
    assert namespaced_thread_id(*args) == expected


@pytest.mark.parametrize("empty", range(4))
def test_any_empty_argument_raises(empty: int) -> None:
    """不給預設值：缺身分的呼叫者落進同一格命名空間，等於跨使用者讀取。"""
    args = ["agent", "tenant", "user", "conv"]
    args[empty] = ""
    with pytest.raises(ValueError):
        namespaced_thread_id(*args)


def test_same_client_value_differs_per_user_tenant_and_agent() -> None:
    base = namespaced_thread_id("a", "t", "u1", "same")
    assert base != namespaced_thread_id("a", "t", "u2", "same")
    assert base != namespaced_thread_id("a", "t2", "u1", "same")
    assert base != namespaced_thread_id("b", "t", "u1", "same")


def test_sending_someone_elses_thread_id_does_not_address_it() -> None:
    victim = namespaced_thread_id("a", "t", "victim", "conv-1")
    assert namespaced_thread_id("a", "t", "attacker", victim) != victim


def test_stable_and_keeps_conversations_apart() -> None:
    assert namespaced_thread_id("a", "t", "u", "c1") == namespaced_thread_id("a", "t", "u", "c1")
    assert namespaced_thread_id("a", "t", "u", "c1") != namespaced_thread_id("a", "t", "u", "c2")
