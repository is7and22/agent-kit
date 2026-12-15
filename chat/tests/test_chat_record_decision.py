"""人的決定進紀錄（單子規則 6、驗收 5）：中斷那一筆記中斷 id，續答那一筆帶決定且對得上。

假 agent：一個節點先 `interrupt()` 出卡片，續答後依決定回一句話。串流與同步入口都走核心。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from dev.chat.agui import build_copilot_router
from dev.chat.core import RecordingConfig
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.record_part import submit_record_part
from dev.chat.state import ChatState
from dev.record import AgentVersion, Answer, DecisionAction, NewAnswer, TurnKind



class FakeStore:
    """只收回答；欄位照 `NewAnswer` 原樣搬進 `Answer`。"""

    def __init__(self) -> None:
        self.answers: list[Answer] = []

    async def add_answer(self, new: NewAnswer) -> Answer:
        key = new.key
        fields = {k: v for k, v in vars(new).items() if k not in ("actor", "version")}
        answer = Answer(
            answer_id=f"ans-{len(self.answers) + 1}",
            agent=key.agent,
            user_id=key.user_id,
            actor_role=new.actor.role,
            graph_version=new.version.graph,
            prompt_version=new.version.prompt,
            created_at=datetime.now(UTC),
            **fields,
        )
        self.answers.append(answer)
        return answer

AGENT_ID = "demo"
CARD = {"type": "confirm_card", "payload": {"question": "要繼續嗎？"}}


@text_reply_node
async def _confirm(state: ChatState) -> dict[str, Any]:
    decision = interrupt(CARD)
    if isinstance(decision, dict) and decision.get("as_role"):
        submit_record_part(role=str(decision["as_role"]))
    answer = "已確認" if isinstance(decision, dict) and decision.get("confirmed") else "已取消"
    return {"messages": [AIMessage(content=answer)]}


def _agent() -> IntentRouter:
    builder = StateGraph(ChatState)
    builder.add_node("confirm", _confirm)
    builder.add_edge(START, "confirm")
    builder.add_edge("confirm", END)
    return IntentRouter(flows={"main": builder.compile()}, default_flow="main", checkpointer=MemorySaver())


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": request.headers.get("x-user", "user-a"), "user_token": "", "role": "member"}


def _app(store: FakeStore, *, sync: bool = False) -> FastAPI:
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r, agent=_agent(): agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            recording=RecordingConfig(
                store=lambda r: store, version=AgentVersion(graph="g", prompt="p"), trace_id_of=lambda r: None
            ),
            sync_endpoint=sync,
        ),
        prefix="/agui",
    )
    return app


async def _turn(client: httpx.AsyncClient, path: str, **extra: Any) -> Any:
    body = {"threadId": "conv-1", "runId": "run", "messages": [{"role": "user", "content": "開始"}], **extra}
    resp = await client.post(f"/agui/agent/{AGENT_ID}/{path}", json=body)
    assert resp.status_code == 200, resp.text
    if path == "invoke":
        return resp.json()
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def _interrupt_id(result: Any) -> str:
    if isinstance(result, dict):
        (card,) = result["interrupts"]
    else:
        (card,) = result[-1]["outcome"]["interrupts"]
    return str(card["id"])


@pytest.mark.parametrize("path", ["run", "invoke"])
async def test_resume_row_carries_decision_matching_interrupt_row(path: str) -> None:
    """會紅：決定沒進紀錄、中斷那筆沒有 id 或兩筆的 id 對不上。"""
    store = FakeStore()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store, sync=path == "invoke")), base_url="http://t") as c:
        interrupt_id = _interrupt_id(await _turn(c, path))
        payload = {"confirmed": True, "edited": {"note": "改過的內容"}, "reason": "確認過了"}
        await _turn(c, path, resume=[{"interruptId": interrupt_id, "status": "resolved", "payload": payload}])

    first, second = store.answers
    assert first.outcome == "interrupt" and first.interrupt_ids == (interrupt_id,) and first.decision is None
    assert second.turn_kind is TurnKind.RESUME and second.interrupt_ids == ()
    d = second.decision
    assert d is not None
    assert (d.user_id, d.role, d.interrupt_id, d.action) == ("user-a", "member", interrupt_id, DecisionAction.CONFIRM)
    assert (d.edited, d.reason) == ({"note": "改過的內容"}, "確認過了")
    assert d.decided_at.tzinfo is not None and d.decided_at <= second.created_at
    # 同一件事：同一個對話鍵、續答的 interrupt_id 在中斷那筆的 interrupt_ids 裡
    assert second.conversation_key == first.conversation_key and d.interrupt_id in first.interrupt_ids


@pytest.mark.parametrize(
    "entry",
    [
        {"status": "cancelled"},
        {"status": "resolved", "payload": {"approve": "yes"}},
        {"status": "resolved", "payload": "ok"},
        {"status": "resolved", "payload": {"confirmed": False, "reason": {"code": 1}}},
    ],
)
async def test_unrecognized_or_cancelled_decision_is_recorded_as_cancel(entry: dict[str, Any]) -> None:
    store = FakeStore()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as c:
        interrupt_id = _interrupt_id(await _turn(c, "run"))
        await _turn(c, "run", resume=[{"interruptId": interrupt_id, **entry}])
    d = store.answers[1].decision
    assert d is not None and d.action is DecisionAction.CANCEL and d.interrupt_id == interrupt_id
    payload = entry.get("payload")
    expected_reason = '{"code": 1}' if isinstance(payload, dict) and "reason" in payload else None
    assert (d.edited, d.reason) == (None, expected_reason)


async def test_decision_role_follows_agent_part() -> None:
    """回覆者的角色與這一筆的角色同一個值：agent 交了角色就用 agent 的。"""
    store = FakeStore()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as c:
        interrupt_id = _interrupt_id(await _turn(c, "run"))
        payload = {"confirmed": True, "as_role": "fake-approver"}
        await _turn(c, "run", resume=[{"interruptId": interrupt_id, "status": "resolved", "payload": payload}])
    second = store.answers[1]
    assert second.decision is not None
    assert second.actor_role == second.decision.role == "fake-approver"


async def test_rejected_resume_writes_nothing() -> None:
    """interruptId 對不上的續答沒有跑圖，照舊不寫（不會留下一筆帶決定的紀錄）。"""
    store = FakeStore()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store)), base_url="http://t") as c:
        await _turn(c, "run")
        await _turn(c, "run", resume=[{"interruptId": "not-the-card", "status": "resolved", "payload": {"confirmed": True}}])
    assert len(store.answers) == 1
