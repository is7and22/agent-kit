"""`dev.contracts.inference`：巢狀宣告內層優先、時限取較早者、節點包裝保留簽名。"""

from __future__ import annotations

import inspect
import time

import pytest

from dev.contracts.inference import InferencePriority, call_policy, current_call_policy, with_call_policy


def test_default_is_empty() -> None:
    policy = current_call_policy()
    assert policy.priority is None and policy.remaining() is None


def test_inner_priority_wins_and_outer_is_restored() -> None:
    with call_policy(priority="sheddable"):
        with call_policy(priority=InferencePriority.CRITICAL):
            assert current_call_policy().priority is InferencePriority.CRITICAL
        with call_policy(timeout_s=5):
            assert current_call_policy().priority is InferencePriority.SHEDDABLE
    assert current_call_policy().priority is None


def test_deadline_takes_the_earlier() -> None:
    with call_policy(timeout_s=1):
        with call_policy(timeout_s=60):
            remaining = current_call_policy().remaining()
            assert remaining is not None and remaining <= 1
        with call_policy(timeout_s=0.2):
            remaining = current_call_policy().remaining()
            assert remaining is not None and remaining <= 0.2


@pytest.mark.parametrize("kwargs", [{"priority": "urgent"}, {"timeout_s": 0}, {"timeout_s": -1}])
def test_invalid_values(kwargs: dict) -> None:
    with pytest.raises(ValueError), call_policy(**kwargs):
        pass
    with pytest.raises(ValueError):
        with_call_policy(lambda s: s, **kwargs)


async def test_node_wrapper_sync_and_async() -> None:
    def sync_node(state: dict, config: dict) -> object:
        return current_call_policy()

    async def async_node(state: dict) -> object:
        return current_call_policy()

    sync_node.marker = "kept"  # type: ignore[attr-defined]
    wrapped = with_call_policy(sync_node, priority="critical", timeout_s=3)
    assert list(inspect.signature(wrapped).parameters) == ["state", "config"]
    assert wrapped.marker == "kept"  # type: ignore[attr-defined]
    started = time.monotonic()
    policy = wrapped({}, {})
    assert policy.priority is InferencePriority.CRITICAL
    assert policy.deadline is not None and policy.deadline - started <= 3.01

    awrapped = with_call_policy(async_node, priority="standard")
    assert inspect.iscoroutinefunction(awrapped)
    assert (await awrapped({})).priority is InferencePriority.STANDARD
    assert current_call_policy().priority is None
