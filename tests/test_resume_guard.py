"""續跑的防護：interruptId 比對、同一段對話一次一個 resume、錯誤文字不外洩、客戶端旁路。

全部走真的 HTTP（httpx 的 ASGI transport）打 `build_copilot_router` 掛出來的端點，
卡片 id 一律從上一輪串流的 `RUN_FINISHED` 取：測試自己組 id 的話，端點送出的 id
不是 LangGraph 的 `Interrupt.id` 也照樣綠。

示範 flow：確認節點只做 `interrupt()`，寫入放在下一個節點。寫入次數是每支測試的
判準：防護漏了，症狀就是寫兩次。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from dev.chat.agui import RESUME_REJECTED_MESSAGE, RUN_ERROR_MESSAGE, build_copilot_router
from dev.chat.declare import Checkpoint, implements, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState

AGENT_ID = "demo"
SECRET = "secret-xyz"


@dataclass
class _Writer:
    """寫入節點的行為與計數。`mode`：ok／fail（丟含 SECRET 的例外）／hang（等到被取消）。"""

    mode: str = "ok"
    delay: float = 0.0
    calls: int = 0
    started: asyncio.Event = field(default_factory=asyncio.Event)


def _same_node_flow(writer: _Writer) -> Any:
    """確認與寫入在同一個節點：續跑時整個節點重跑，`interrupt()` 回上一次的回答。"""

    @text_reply_node
    @implements(Checkpoint.STATE_MANAGEMENT)
    async def confirm_and_write(state: ChatState) -> dict[str, Any]:
        interrupt({"type": "confirm_card", "payload": {}})
        writer.calls += 1
        raise RuntimeError(SECRET)

    builder = StateGraph(ChatState)
    builder.add_node("confirm_and_write", confirm_and_write)
    builder.add_edge(START, "confirm_and_write")
    builder.add_edge("confirm_and_write", END)
    return builder.compile()


def _flow(writer: _Writer, cards: int) -> Any:
    if cards == 0:
        return _same_node_flow(writer)
    builder = StateGraph(ChatState)

    def card_node(n: int) -> Any:
        @text_reply_node
        @implements(Checkpoint.STATE_MANAGEMENT)
        async def node(state: ChatState) -> dict[str, Any]:
            interrupt({"type": "confirm_card", "payload": {"step": n}})
            return {}

        return node

    @text_reply_node
    @implements(Checkpoint.STATE_MANAGEMENT)
    async def write(state: ChatState) -> dict[str, Any]:
        writer.started.set()
        if writer.mode == "hang":
            await asyncio.sleep(60)
        if writer.delay:
            await asyncio.sleep(writer.delay)
        writer.calls += 1
        if writer.mode == "fail":
            raise RuntimeError(SECRET)
        return {"messages": [AIMessage(content="已寫入")]}

    prev = START
    for n in range(1, cards + 1):
        builder.add_node(f"card{n}", card_node(n))
        builder.add_edge(prev, f"card{n}")
        prev = f"card{n}"
    builder.add_node("write", write)
    builder.add_edge(prev, "write")
    builder.add_edge("write", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-1", "user_id": "user-1", "user_token": "test-token"}


def _client(writer: _Writer, *, cards: int = 1, **router_kwargs: Any) -> httpx.AsyncClient:
    """`cards`：確認節點數；0 是確認與寫入同一個節點（`_same_node_flow`）。"""
    app = FastAPI()
    app.state.agent = IntentRouter(
        flows={"confirm": _flow(writer, cards)},
        default_flow="confirm",
        checkpointer=MemorySaver(),
        confidence_threshold=0.5,
    )
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            **router_kwargs,
        ),
        prefix="/agui",
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _events(raw: str) -> list[dict[str, Any]]:
    out = []
    for block in raw.split("\n\n"):
        data = [ln[len("data:") :].lstrip() for ln in block.split("\n") if ln.startswith("data:")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out


async def _post(client: httpx.AsyncClient, body: dict[str, Any]) -> str:
    resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
    assert resp.status_code == 200, resp.text
    return resp.text


async def _start(client: httpx.AsyncClient, thread: str = "conv-1") -> str:
    """送第一則訊息，回這一輪 RUN_FINISHED 帶出去的卡片 id。"""
    return _card_id(_events(await _post(client, {"threadId": thread, "messages": [{"role": "user", "content": "開始"}]})))


def _card_id(events: list[dict[str, Any]]) -> str:
    last = events[-1]
    assert last["type"] == "RUN_FINISHED" and last["outcome"]["type"] == "interrupt", events
    (card,) = last["outcome"]["interrupts"]
    return str(card["id"])


def _resume_body(card_id: str, thread: str = "conv-1") -> dict[str, Any]:
    return {
        "threadId": thread,
        "messages": [],
        "resume": [{"interruptId": card_id, "status": "resolved", "payload": {"confirmed": True}}],
    }


async def _resume(client: httpx.AsyncClient, card_id: str) -> list[dict[str, Any]]:
    return _events(await _post(client, _resume_body(card_id)))


def _rejected(events: list[dict[str, Any]]) -> bool:
    return [e["type"] for e in events] == ["RUN_STARTED", "RUN_ERROR"]


async def test_stale_card_id_does_not_answer_the_new_card() -> None:
    """舊卡片的 id 回應新卡片：拒絕，寫入 0 次。新卡片自己的 id 照常續跑。"""
    writer = _Writer()
    async with _client(writer, cards=2) as client:
        first = await _start(client)
        second = _card_id(await _resume(client, first))
        assert second != first

        stale = await _resume(client, first)
        assert _rejected(stale), stale
        assert stale[-1]["message"] == RESUME_REJECTED_MESSAGE
        assert writer.calls == 0

        done = await _resume(client, second)
        assert done[-1]["outcome"] == {"type": "success"}
        assert writer.calls == 1


async def test_concurrent_resumes_of_the_same_card_write_once() -> None:
    """同一個 id 的兩個 resume 同時送：寫入 1 次，另一個 RUN_ERROR。"""
    writer = _Writer(delay=0.05)
    async with _client(writer) as client:
        card = await _start(client)
        results = await asyncio.gather(_resume(client, card), _resume(client, card))

    assert writer.calls == 1
    assert sorted(r[-1]["type"] for r in results) == ["RUN_ERROR", "RUN_FINISHED"]


async def test_resending_after_a_failed_write_does_not_write_again() -> None:
    """確認後寫入失敗，再送同一個 id：拒絕，寫入次數不增加。"""
    writer = _Writer(mode="fail")
    async with _client(writer) as client:
        card = await _start(client)
        failed = await _resume(client, card)
        assert failed[-1]["type"] == "RUN_ERROR"
        assert writer.calls == 1

        again = await _resume(client, card)
        assert _rejected(again), again
        assert writer.calls == 1


async def test_resending_after_a_failed_same_node_write_is_rejected() -> None:
    """確認與寫入同一個節點、寫入丟例外，再送同一個 id：拒絕，寫入次數不增加。

    這時最深層的 task 仍列著那張卡片，只靠「帶 error 的 task 不算」擋。
    """
    writer = _Writer()
    async with _client(writer, cards=0) as client:
        card = await _start(client)
        failed = await _resume(client, card)
        assert failed[-1]["type"] == "RUN_ERROR"
        assert writer.calls == 1

        again = await _resume(client, card)
        assert _rejected(again), again
        assert writer.calls == 1


async def test_resending_after_a_cancelled_write_is_rejected() -> None:
    """確認與寫入分兩個節點時，寫入中途斷線取消，重送同一個 id：拒絕，寫入 0 次。

    也驗鎖在取消時有放掉：沒放的話重送會一直等，`wait_for` 逾時。
    """
    writer = _Writer(mode="hang")
    async with _client(writer) as client:
        card = await _start(client)
        inflight = asyncio.create_task(_post(client, _resume_body(card)))
        await asyncio.wait_for(writer.started.wait(), timeout=5)
        inflight.cancel()
        with pytest.raises(asyncio.CancelledError):
            await inflight

        again = await asyncio.wait_for(_resume(client, card), timeout=5)
    assert _rejected(again), again
    assert writer.calls == 0


async def test_error_text_does_not_leak_the_exception() -> None:
    """flow 丟 RuntimeError("secret-xyz")：串流裡找不到 secret-xyz，RUN_ERROR 是固定文字。"""
    writer = _Writer(mode="fail")
    async with _client(writer) as client:
        card = await _start(client)
        raw = await _post(client, _resume_body(card))

    assert SECRET not in raw
    assert _events(raw)[-1] == {"type": "RUN_ERROR", "message": RUN_ERROR_MESSAGE}


async def test_error_message_hook_chooses_the_text() -> None:
    """注入的 error_message 回字串就用它，回 None 用固定文字。"""
    seen: list[BaseException] = []

    def error_message(exc: BaseException) -> str | None:
        seen.append(exc)
        return "請稍後再試一次" if isinstance(exc, RuntimeError) else None

    writer = _Writer(mode="fail")
    async with _client(writer, error_message=error_message) as client:
        card = await _start(client)
        failed = await _resume(client, card)
        rejected = await _resume(client, card)

    assert failed[-1] == {"type": "RUN_ERROR", "message": "請稍後再試一次"}
    assert rejected[-1] == {"type": "RUN_ERROR", "message": RESUME_REJECTED_MESSAGE}
    # IntentRouter 接住的例外只剩字串，包成 RuntimeError 交出來
    assert isinstance(seen[0], RuntimeError) and SECRET in str(seen[0])


async def test_forwarded_props_resume_does_not_resume() -> None:
    """只帶 forwardedProps.command.resume、沒有頂層 resume：不續跑，這一輪仍停在卡片上。"""
    writer = _Writer()
    async with _client(writer) as client:
        await _start(client)
        events = _events(
            await _post(
                client,
                {
                    "threadId": "conv-1",
                    "messages": [],
                    "forwardedProps": {"command": {"resume": {"confirmed": True}}},
                },
            )
        )

    assert writer.calls == 0
    _card_id(events)  # 以卡片結束，不是 success
