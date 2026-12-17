"""`IntentRouter(inference_priority=, turn_timeout_s=)`：一輪的優先序與時限傳得到 flow 裡的節點。"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.contracts.inference import CallPolicy, InferencePriority, current_call_policy, with_call_policy


def _router(seen: list[CallPolicy], **kwargs: Any) -> IntentRouter:
    async def answer(state: ChatState) -> dict[str, Any]:
        seen.append(current_call_policy())
        return {"messages": [AIMessage(content="ok")]}

    builder = StateGraph(ChatState)
    builder.add_node("answer", with_call_policy(answer, timeout_s=60))
    builder.add_edge(START, "answer")
    builder.add_edge("answer", END)
    return IntentRouter(flows={"a": builder.compile()}, default_flow="a", checkpointer=MemorySaver(), **kwargs)


async def test_turn_policy_reaches_nodes_in_chat_and_stream() -> None:
    seen: list[CallPolicy] = []
    router = _router(seen, inference_priority="sheddable", turn_timeout_s=5)
    await router.chat("t1", "hi")
    async for _ in router.astream_events(thread_id="t2", message="hi"):
        pass
    assert [p.priority for p in seen] == [InferencePriority.SHEDDABLE] * 2
    for policy in seen:
        remaining = policy.remaining()
        # 節點宣告 60 秒，仍被這一輪的 5 秒壓住
        assert remaining is not None and 0 < remaining <= 5


async def test_no_turn_policy_by_default() -> None:
    seen: list[CallPolicy] = []
    await _router(seen).chat("t1", "hi")
    assert seen[0].priority is None
    assert seen[0].remaining() is not None  # 只有節點自己的 60 秒


def test_invalid_turn_policy_fails_at_construction() -> None:
    with pytest.raises(ValueError):
        _router([], inference_priority="urgent")
    with pytest.raises(ValueError):
        _router([], turn_timeout_s=0)
