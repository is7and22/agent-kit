"""追蹤 callbacks 由呼叫端注入：建構時的在前、單次請求的在後，原樣進 graph config。

三個入口（`chat`／`astream_events`／`aresume_events`）都要守：接入端常只改其中一支，
漏接的那支追蹤就靜默斷掉。兩邊都沒給時，config 不得出現 `callbacks` 鍵。
"""
from __future__ import annotations

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

import dev.chat.intent_router as intent_router_module
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState


class _Recorder(BaseCallbackHandler):
    """每收到一次 chain start 就把自己的名字記進共用的 log。"""

    def __init__(self, name: str, log: list[str]):
        self.name = name
        self.log = log

    def on_chain_start(self, serialized, inputs, **kwargs):
        self.log.append(self.name)


def _ask_flow():
    @text_reply_node
    async def ask(state: ChatState) -> dict:
        answer = interrupt({"type": "ask", "payload": {"text": "繼續嗎？"}})
        return {"messages": [AIMessage(content=f"收到：{answer}")]}

    builder = StateGraph(ChatState)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    return builder.compile()


def _echo_flow():
    @text_reply_node
    async def echo(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="ok")]}

    builder = StateGraph(ChatState)
    builder.add_node("echo", echo)
    builder.add_edge(START, "echo")
    builder.add_edge("echo", END)
    return builder.compile()


def _router(flow, callbacks=()) -> IntentRouter:
    return IntentRouter(
        flows={"main": flow}, default_flow="main",
        checkpointer=MemorySaver(), confidence_threshold=0.5,
        callbacks=callbacks,
    )


@pytest.fixture
def captured_configs(monkeypatch):
    """攔下 router 交給 graph 的每一份 config。"""
    configs: list[dict] = []
    original = intent_router_module.build_run_config

    def spy(ctx, callbacks=()):
        config = original(ctx, callbacks=callbacks)
        configs.append(config)
        return config

    monkeypatch.setattr(intent_router_module, "build_run_config", spy)
    return configs


async def _drain(it):
    return [e async for e in it]


@pytest.mark.asyncio
async def test_all_entrypoints_put_constructor_callbacks_first(captured_configs):
    log: list[str] = []
    ctor, req = _Recorder("ctor", log), _Recorder("req", log)
    router = _router(_ask_flow(), callbacks=[ctor])

    await _drain(router.astream_events(thread_id="cb-1", message="開始", callbacks=[req]))
    await _drain(router.aresume_events(thread_id="cb-1", decision="好", callbacks=[req]))
    await router.chat(thread_id="cb-2", message="再一次", callbacks=[req])

    assert len(captured_configs) == 3
    for config in captured_configs:
        assert config["callbacks"] == [ctor, req], "建構時的 callbacks 必須在前"

    # 真的有被 graph 呼叫到。事件層的先後不斷言：同步 handler 在 async 執行時會被
    # 丟進 executor，跨 handler 的順序不保證；順序的契約是 config 裡的清單。
    assert "ctor" in log and "req" in log, f"callbacks 沒有被 graph 呼叫到：{log}"


@pytest.mark.asyncio
async def test_per_request_callbacks_alone_are_passed(captured_configs):
    req = _Recorder("req", [])
    router = _router(_echo_flow())
    await router.chat(thread_id="cb-3", message="x", callbacks=[req])
    assert captured_configs[0]["callbacks"] == [req]


@pytest.mark.asyncio
async def test_constructor_callbacks_alone_are_passed(captured_configs):
    ctor = _Recorder("ctor", [])
    router = _router(_echo_flow(), callbacks=[ctor])
    await _drain(router.astream_events(thread_id="cb-4", message="x"))
    assert captured_configs[0]["callbacks"] == [ctor]


@pytest.mark.asyncio
async def test_no_callbacks_means_no_callbacks_key(captured_configs):
    """兩邊都沒給：config 不放 `callbacks`，也不放追蹤 metadata。"""
    router = _router(_ask_flow())
    await _drain(router.astream_events(thread_id="cb-5", message="開始"))
    await _drain(router.aresume_events(thread_id="cb-5", decision="好"))
    await router.chat(thread_id="cb-6", message="x")

    assert len(captured_configs) == 3
    for config in captured_configs:
        assert "callbacks" not in config
        assert "metadata" not in config


@pytest.mark.asyncio
async def test_per_request_callbacks_do_not_leak_into_next_request(captured_configs):
    """單次請求的 callbacks 不得被 router 記住，下一個請求不該再收到。"""
    ctor, req = _Recorder("ctor", []), _Recorder("req", [])
    router = _router(_echo_flow(), callbacks=[ctor])
    await router.chat(thread_id="cb-7", message="x", callbacks=[req])
    await router.chat(thread_id="cb-8", message="y")
    assert captured_configs[1]["callbacks"] == [ctor]
