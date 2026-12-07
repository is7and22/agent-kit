"""端到端：示範 graph 經 `build_copilot_router` 掛到 FastAPI，走「送訊息 → interrupt → resume → 完成」。

示範 graph 不含任何業務：一個 flow、一個節點，節點先 `interrupt()` 請使用者確認，
resume 後依確認結果回一句話。整條走真的 HTTP（httpx 的 ASGI transport）與真的
SSE 線材格式，驗的是 AG-UI 客戶端實際看到的事件。
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from dev.chat.agui import build_copilot_router
from dev.chat.declare import Checkpoint, implements, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState

AGENT_ID = "demo"
CARD = {"type": "confirm_card", "payload": {"question": "要繼續嗎？"}}


@text_reply_node
@implements(Checkpoint.STATE_MANAGEMENT)
async def _confirm_node(state: ChatState) -> dict[str, Any]:
    decision = interrupt(CARD)
    answer = "已確認" if isinstance(decision, dict) and decision.get("confirmed") else "已取消"
    return {"messages": [AIMessage(content=answer)]}


def _demo_flow() -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("confirm", _confirm_node)
    builder.add_edge(START, "confirm")
    builder.add_edge("confirm", END)
    return builder.compile()


class _RecordingHandler(BaseCallbackHandler):
    """記下 graph 有沒有把注入的 callbacks 帶進執行。"""

    def __init__(self) -> None:
        self.chain_starts = 0

    def on_chain_start(
        self, serialized: dict[str, Any] | None, inputs: Any, *, run_id: UUID, **kwargs: Any
    ) -> None:
        self.chain_starts += 1


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-1", "user_id": "user-1", "user_token": "test-token"}


def _app(handler: BaseCallbackHandler) -> FastAPI:
    app = FastAPI()
    app.state.agent = IntentRouter(
        flows={"confirm": _demo_flow()},
        default_flow="confirm",
        checkpointer=MemorySaver(),
        confidence_threshold=0.5,
    )
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            callbacks=[handler],
        ),
        prefix="/agui",
    )
    return app


def _events(raw: str) -> list[dict[str, Any]]:
    """照 AG-UI 客戶端的做法切 SSE：以空行分塊，每塊的 data 行合起來 JSON.parse。"""
    assert "\r\n" not in raw
    out = []
    for block in raw.split("\n\n"):
        data = [ln[len("data:") :].lstrip() for ln in block.split("\n") if ln.startswith("data:")]
        if data:
            out.append(json.loads("\n".join(data)))
    return out


async def _run(client: httpx.AsyncClient, body: dict[str, Any]) -> list[dict[str, Any]]:
    resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
    assert resp.status_code == 200, resp.text
    return _events(resp.text)


@pytest.mark.parametrize(("confirmed", "reply"), [(True, "已確認"), (False, "已取消")])
async def test_message_interrupt_resume_finish(confirmed: bool, reply: str) -> None:
    handler = _RecordingHandler()
    transport = httpx.ASGITransport(app=_app(handler))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. 送訊息 → run 以 interrupt 結束
        first = await _run(
            client,
            {"threadId": "conv-1", "runId": "run-1", "messages": [{"role": "user", "content": "開始"}]},
        )
        assert first[0] == {"type": "RUN_STARTED", "threadId": first[0]["threadId"], "runId": "run-1"}
        assert first[-1]["type"] == "RUN_FINISHED"
        outcome = first[-1]["outcome"]
        assert outcome["type"] == "interrupt"
        (pending,) = outcome["interrupts"]
        assert pending["reason"] == "input_required"
        assert pending["metadata"] == CARD
        assert not any(e["type"] == "TEXT_MESSAGE_CONTENT" for e in first)

        # 2. resume（AG-UI 的陣列形狀）→ 節點拿到 payload，run 正常完成
        second = await _run(
            client,
            {
                "threadId": "conv-1",
                "runId": "run-2",
                "messages": [{"role": "user", "content": "開始"}],
                "resume": [
                    {"interruptId": pending["id"], "status": "resolved", "payload": {"confirmed": confirmed}}
                ],
            },
        )

    types = [e["type"] for e in second]
    assert types[0] == "RUN_STARTED"
    assert types[-1] == "RUN_FINISHED"
    assert second[-1]["outcome"] == {"type": "success"}
    text = "".join(e["delta"] for e in second if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert text == reply
    # thread 是伺服器組出來的命名空間，不是前端給的值
    assert second[0]["threadId"].startswith(f"{AGENT_ID}:tenant-1:user-1:")
    assert second[0]["threadId"] == first[0]["threadId"]
    # 注入的 callbacks 原樣進了 graph 的 config
    assert handler.chain_starts > 0
