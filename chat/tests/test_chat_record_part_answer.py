"""agent 交回答欄（`submit_record_part(answer=)`）：以 interrupt 結束的一輪，回答欄是 agent 交的句子。

假 agent：`ask` 節點交 `answer` 後 `interrupt()` 出卡片；續答後 `reply` 回一句話，可再交一次 `answer`。
串流與同步入口都走核心；一般結束另用一個只有 `reply` 的圖，舊接法 `record_turns` 也跑一次。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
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
from dev.chat.record import record_turns
from dev.chat.record_part import collect_record_part, submit_record_part
from dev.chat.state import ChatState
from dev.record import AgentVersion, Answer, NewAnswer, TurnKind

AGENT_ID = "demo"
VERSION = AgentVersion(graph="g", prompt="p")
CARD_TEXT = "請把問題講完整：要查哪一段時間？"
RESUME_ANSWER = "續答那一輪 agent 交的回答"
REPLY = "這是回答"
GIVEN = "agent 交的回答"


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


@dataclass
class _Plan:
    ask: bool = True  # 先 interrupt 出卡片
    ask_answer: str | None = CARD_TEXT
    reply_answer: str | None = None
    skip: bool = False


def _agent(plan: _Plan) -> IntentRouter:
    async def ask(state: ChatState) -> dict[str, Any]:
        if plan.skip:
            submit_record_part(record=False)
        if plan.ask_answer is not None:
            submit_record_part(answer=plan.ask_answer)
        interrupt({"type": "ask", "payload": {"text": CARD_TEXT}})
        return {}

    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        if plan.skip:
            submit_record_part(record=False)
        if plan.reply_answer is not None:
            submit_record_part(answer=plan.reply_answer)
        return {"messages": [AIMessage(content=REPLY)]}

    builder = StateGraph(ChatState)
    builder.add_node("reply", reply)
    if plan.ask:
        builder.add_node("ask", ask)
        builder.add_edge(START, "ask")
        builder.add_edge("ask", "reply")
    else:
        builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    return IntentRouter(flows={"main": builder.compile()}, default_flow="main", checkpointer=MemorySaver())


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": "user-a", "user_token": "", "role": "member"}


def _app(store: FakeStore, plan: _Plan, *, sync: bool = False, legacy: bool = False) -> FastAPI:
    agent = _agent(plan)
    if legacy:
        kwargs: dict[str, Any] = {
            "get_agent": record_turns(
                lambda r: agent, store=lambda r: store, version=VERSION, verify_token=_verify, trace_id_of=lambda r: None
            )
        }
    else:
        kwargs = {
            "get_agent": lambda r: agent,
            "recording": RecordingConfig(store=lambda r: store, version=VERSION, trace_id_of=lambda r: None),
        }
    app = FastAPI()
    app.include_router(
        build_copilot_router(verify_token=_verify, agent_id=AGENT_ID, sync_endpoint=sync, **kwargs), prefix="/agui"
    )
    return app


async def _turn(client: httpx.AsyncClient, path: str, **extra: Any) -> Any:
    body = {"threadId": "conv-1", "runId": "run", "messages": [{"role": "user", "content": "查一下"}], **extra}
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


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ── 驗收 1：以 interrupt 結束的一輪 ─────────────────────────────────────


@pytest.mark.parametrize("path", ["run", "invoke"])
async def test_interrupt_turn_answer_is_what_agent_gave_and_resume_does_not_overwrite_it(path: str) -> None:
    """會紅：中斷那一筆的回答欄是空字串；或續答交的 answer 蓋到中斷那一筆。"""
    store = FakeStore()
    async with _client(_app(store, _Plan(reply_answer=RESUME_ANSWER), sync=path == "invoke")) as c:
        interrupt_id = _interrupt_id(await _turn(c, path))
        await _turn(c, path, resume=[{"interruptId": interrupt_id, "status": "resolved", "payload": {"confirmed": True}}])

    first, second = store.answers
    assert (first.outcome, first.answer, first.interrupt_ids) == ("interrupt", CARD_TEXT, (interrupt_id,))
    assert (second.turn_kind, second.outcome, second.answer) == (TurnKind.RESUME, "done", RESUME_ANSWER)


async def test_interrupt_turn_without_answer_stays_empty_as_before() -> None:
    """不交 answer：中斷那一筆照 v0.13.1 只收 text 事件（空字串）；續答那一筆是 text 事件的文字。"""
    store = FakeStore()
    async with _client(_app(store, _Plan(ask_answer=None))) as c:
        interrupt_id = _interrupt_id(await _turn(c, "run"))
        await _turn(c, "run", resume=[{"interruptId": interrupt_id, "status": "resolved", "payload": {"confirmed": True}}])
    assert [a.answer for a in store.answers] == ["", REPLY]


# ── 驗收 2：一般結束的一輪 ─────────────────────────────────────────────


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("given", [GIVEN, None])
async def test_normal_turn_answer_given_wins_otherwise_text_events(given: str | None, legacy: bool) -> None:
    """會紅：交了卻寫 text 事件的文字；或不交卻被清空。核心與舊接法 `record_turns` 都收。"""
    store = FakeStore()
    async with _client(_app(store, _Plan(ask=False, reply_answer=given), legacy=legacy)) as c:
        await _turn(c, "run")
    (a,) = store.answers
    assert (a.outcome, a.answer) == ("done", REPLY if given is None else given)


async def test_empty_string_answer_is_kept() -> None:
    """交空字串也算交了（`None` 才是沒交）。"""
    store = FakeStore()
    async with _client(_app(store, _Plan(ask=False, reply_answer=""))) as c:
        await _turn(c, "run")
    assert [a.answer for a in store.answers] == [""]


# ── 規則 3：與 record=False 並用 ───────────────────────────────────────


async def test_answer_with_record_false_writes_nothing() -> None:
    store = FakeStore()
    async with _client(_app(store, _Plan(skip=True))) as c:
        await _turn(c, "run")
    async with _client(_app(store, _Plan(ask=False, reply_answer=GIVEN, skip=True))) as c:
        await _turn(c, "run")
    assert store.answers == []


# ── 規則 2：型別 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", [1, b"bytes", ["x"]])
def test_non_string_answer_raises_type_error(bad: Any) -> None:
    with collect_record_part(), pytest.raises(TypeError):
        submit_record_part(answer=bad)


def test_later_answer_wins() -> None:
    with collect_record_part() as bucket:
        submit_record_part(answer="a")
        submit_record_part(role="r")
        submit_record_part(answer="b")
    assert (bucket.part.answer, bucket.part.role) == ("b", "r")
