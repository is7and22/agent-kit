"""自寫節點裡的工具呼叫記到該節點的 `NodeTiming.tool_calls`（LangChain tool 與 `report_tool_call` 兩條路）。"""

from __future__ import annotations

import asyncio
import operator
from collections.abc import Iterator
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph

from dev.chat.flow_builders import build_react_subgraph
from dev.chat.turn_timing import TurnTimingCollector, areport_tool_call, report_tool_call
from dev.record import ToolCallTarget, TurnTiming

TARGETS = {"lookup": "item_id", "fetch_remote": "ref"}


class _S(TypedDict):
    log: Annotated[list[str], operator.add]


@tool
async def lookup(item_id: str) -> str:
    """查一筆假資料。"""
    return f"found {item_id}"


async def _plain(state: _S) -> dict[str, Any]:
    return {"log": ["plain"]}


def _calls(timing: TurnTiming | None) -> dict[str, tuple[ToolCallTarget, ...]]:
    assert timing is not None
    return {n.node: n.tool_calls for n in timing.nodes}


async def _run(graph: Any, collector: TurnTimingCollector) -> None:
    await graph.ainvoke({"log": []}, config={"callbacks": [collector]})


# ── 驗收 1：自寫節點內呼叫工具，記到該節點，其他節點沒有 ─────────────


async def test_langchain_tool_in_custom_node_is_recorded_on_that_node() -> None:
    """會紅：自寫節點呼叫 LangChain tool 沒記，或記到別的節點。"""

    async def read_item(state: _S, config: RunnableConfig) -> dict[str, Any]:
        await lookup.ainvoke({"item_id": "T-0001"}, config)
        return {"log": ["read"]}

    b = StateGraph(_S)
    b.add_node("before", _plain)
    b.add_node("read_item", read_item)
    b.add_node("after", _plain)
    b.add_edge(START, "before")
    b.add_edge("before", "read_item")
    b.add_edge("read_item", "after")
    b.add_edge("after", END)
    collector = TurnTimingCollector(targets=TARGETS)
    await _run(b.compile(), collector)

    assert _calls(collector.summary()) == {
        "before": (),
        "read_item": (ToolCallTarget("lookup", "T-0001"),),
        "after": (),
    }


async def test_reported_call_in_custom_node_is_recorded_on_that_node() -> None:
    """非 LangChain 的呼叫（自己的 client）用回報入口，async 與 sync 節點各一。會紅：沒記或記錯節點。"""

    async def fetch_async(state: _S) -> dict[str, Any]:
        await areport_tool_call("fetch_remote", {"ref": "R-1", "extra": 1})
        return {"log": ["a"]}

    def fetch_sync(state: _S) -> dict[str, Any]:
        report_tool_call("other_client")  # 沒宣告對象參數、沒給參數：只記名字
        return {"log": ["s"]}

    b = StateGraph(_S)
    b.add_node("fetch_async", fetch_async)
    b.add_node("quiet", _plain)
    b.add_node("fetch_sync", fetch_sync)
    b.add_edge(START, "fetch_async")
    b.add_edge("fetch_async", "quiet")
    b.add_edge("quiet", "fetch_sync")
    b.add_edge("fetch_sync", END)
    collector = TurnTimingCollector(targets=TARGETS)
    await _run(b.compile(), collector)

    assert _calls(collector.summary()) == {
        "fetch_async": (ToolCallTarget("fetch_remote", "R-1"),),
        "quiet": (),
        "fetch_sync": (ToolCallTarget("other_client"),),
    }


async def test_report_outside_a_graph_is_a_no_op() -> None:
    report_tool_call("fetch_remote", {"ref": "R-1"})
    await areport_tool_call("fetch_remote", {"ref": "R-1"})


# ── 驗收 2：平行節點各記各的 ──────────────────────────────────────


async def test_parallel_nodes_each_get_only_their_own_calls() -> None:
    """slow 先開始、晚呼叫；fast 後開始、先呼叫。會紅：歸屬靠「最後一個開始的節點」或「最後一個還在跑的節點」。"""
    fast_done = asyncio.Event()

    async def slow(state: _S, config: RunnableConfig) -> dict[str, Any]:
        await fast_done.wait()  # 等 fast 開始並呼叫完才呼叫：那時最後開始的是 fast
        await lookup.ainvoke({"item_id": "SLOW"}, config)
        await areport_tool_call("fetch_remote", {"ref": "R-SLOW"})
        return {"log": ["slow"]}

    async def fast(state: _S, config: RunnableConfig) -> dict[str, Any]:
        await lookup.ainvoke({"item_id": "FAST"}, config)
        await areport_tool_call("fetch_remote", {"ref": "R-FAST"})
        fast_done.set()
        await asyncio.sleep(0)
        return {"log": ["fast"]}

    b = StateGraph(_S)
    b.add_node("slow", slow)
    b.add_node("fast", fast)
    b.add_edge(START, "slow")
    b.add_edge(START, "fast")
    b.add_edge("slow", END)
    b.add_edge("fast", END)
    collector = TurnTimingCollector(targets=TARGETS)
    await _run(b.compile(), collector)

    assert _calls(collector.summary()) == {
        "slow": (ToolCallTarget("lookup", "SLOW"), ToolCallTarget("fetch_remote", "R-SLOW")),
        "fast": (ToolCallTarget("lookup", "FAST"), ToolCallTarget("fetch_remote", "R-FAST")),
    }


async def test_parallel_nodes_inside_subgraph_get_their_own_calls() -> None:
    """子圖裡的平行節點：記到 `外層/內層`，外層節點不列。會紅：記到外層或另一個內層節點。"""
    first_done = asyncio.Event()

    async def one(state: _S, config: RunnableConfig) -> dict[str, Any]:
        await first_done.wait()
        await lookup.ainvoke({"item_id": "ONE"}, config)
        return {"log": ["one"]}

    async def two(state: _S) -> dict[str, Any]:
        await areport_tool_call("fetch_remote", {"ref": "R-TWO"})
        first_done.set()
        return {"log": ["two"]}

    inner = StateGraph(_S)
    inner.add_node("one", one)
    inner.add_node("two", two)
    inner.add_edge(START, "one")
    inner.add_edge(START, "two")
    inner.add_edge("one", END)
    inner.add_edge("two", END)
    outer = StateGraph(_S)
    outer.add_node("route", _plain)
    outer.add_node("flow", inner.compile())
    outer.add_edge(START, "route")
    outer.add_edge("route", "flow")
    outer.add_edge("flow", END)
    collector = TurnTimingCollector(targets=TARGETS)
    await _run(outer.compile(), collector)

    assert _calls(collector.summary()) == {
        "route": (),
        "flow/one": (ToolCallTarget("lookup", "ONE"),),
        "flow/two": (ToolCallTarget("fetch_remote", "R-TWO"),),
    }


async def test_outer_node_that_calls_a_tool_and_a_subgraph_is_kept() -> None:
    """包住子圖的外層節點自己呼叫了工具：要列出來，不然那筆工具呼叫會不見。"""
    inner = StateGraph(_S)
    inner.add_node("draft", _plain)
    inner.add_edge(START, "draft")
    inner.add_edge("draft", END)
    sub = inner.compile()

    async def wrapper(state: _S, config: RunnableConfig) -> dict[str, Any]:
        await areport_tool_call("fetch_remote", {"ref": "R-W"})
        return await sub.ainvoke(state, config)

    outer = StateGraph(_S)
    outer.add_node("wrapper", wrapper)
    outer.add_edge(START, "wrapper")
    outer.add_edge("wrapper", END)
    collector = TurnTimingCollector(targets=TARGETS)
    await _run(outer.compile(), collector)

    assert _calls(collector.summary()) == {
        "wrapper": (ToolCallTarget("fetch_remote", "R-W"),),
        "wrapper/draft": (),
    }


# ── 規則 3：create_agent 的 tools 節點照舊，不重記 ────────────────────


class _ScriptedModel(BaseChatModel):
    responses: list[AIMessage]
    i: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        msg = self.responses[self.i]
        self.i += 1
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(self, *a: Any, **kw: Any) -> Iterator[Any]:  # pragma: no cover — 不走串流
        raise NotImplementedError


async def test_create_agent_tools_node_records_each_call_once() -> None:
    """tools 節點照 inputs 記，ToolNode 跑工具觸發的 `on_tool_start` 不再記。會紅：同一個呼叫記兩次。"""
    model = _ScriptedModel(
        responses=[
            AIMessage(content="", tool_calls=[{"name": "lookup", "args": {"item_id": "T-0009"}, "id": "c1"}]),
            AIMessage(content="完成"),
        ]
    )
    flow = build_react_subgraph(llm=model, tools=[lookup], system_prompt="s")
    collector = TurnTimingCollector(targets=TARGETS)
    await flow.ainvoke({"messages": [HumanMessage("問")]}, config={"callbacks": [collector]})

    timing = collector.summary()
    assert timing is not None
    with_calls = [(n.node, n.tool_calls) for n in timing.nodes if n.tool_calls]
    assert with_calls == [("tools", (ToolCallTarget("lookup", "T-0009"),))]
