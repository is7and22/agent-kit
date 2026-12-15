"""agent 交紀錄的那一部分（`dev.chat.record_part`），核心合併後寫一次。對照單子驗收 1–5。

假 agent：`IntentRouter` 掛一個 flow，`mask → decide → work → reply`。遮蔽在第一個節點交、角色在
中間交、引用在最後一個節點交，收集點要在整輪跑完之後才拿得齊。
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from loguru import logger

from dev.chat.agui import build_copilot_router, namespaced_thread_id
from dev.chat.core import RecordingConfig, TurnInput, TurnRecording, run_turn
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.mcp_entry import run_mcp_turn
from dev.chat.record import record_turns
from dev.chat.record_part import RecordPart, collect_record_part, submit_record_part
from dev.chat.state import ChatState
from dev.record import Actor, AgentVersion, Answer, NewAnswer, Signal, SignalKind
from dev.record.model import SOURCE_OF_KIND

AGENT_ID = "demo"
VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
RAW = "我的電話是 0900-000-000"
MASKED = "我的電話是 [已遮蔽]"
CITED = ({"name": "cite", "status": "done", "service": "fake-docs", "cited": ["doc-1", "doc-2"]},)
AGENT_ROLE = "fake-reviewer"


@dataclass
class _Plan:
    mask: bool = True
    role: str | None = AGENT_ROLE
    cite: bool = True
    skip: bool = False
    fail: bool = False
    reached: asyncio.Event | None = None


def _flow(plan: _Plan) -> Any:
    async def mask(state: ChatState) -> dict[str, Any]:
        if plan.skip:
            submit_record_part(record=False)
        if plan.mask:
            submit_record_part(question=MASKED)
        return {}

    async def decide(state: ChatState) -> dict[str, Any]:
        if plan.role:
            submit_record_part(role=plan.role)
        return {}

    async def work(state: ChatState) -> dict[str, Any]:
        if plan.fail:
            raise RuntimeError("fake failure")
        if plan.reached is not None:
            plan.reached.set()
            await asyncio.sleep(30)
        return {}

    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        if plan.cite:
            submit_record_part(tool_calls=CITED)
        return {"messages": [AIMessage(content="這是回答")]}

    builder = StateGraph(ChatState)
    for name, fn in (("mask", mask), ("decide", decide), ("work", work), ("reply", reply)):
        builder.add_node(name, fn)
    builder.add_edge(START, "mask")
    builder.add_edge("mask", "decide")
    builder.add_edge("decide", "work")
    builder.add_edge("work", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _agent(plan: _Plan) -> IntentRouter:
    return IntentRouter(flows={"main": _flow(plan)}, default_flow="main", checkpointer=MemorySaver())


class FakeStore:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self._ids = itertools.count(1)

    async def add_answer(self, new: NewAnswer) -> Answer:
        key = new.key
        answer = Answer(
            answer_id=f"ans-{next(self._ids)}",
            conversation_key=new.conversation_key,
            client_thread_id=new.client_thread_id,
            agent=key.agent,
            tenant_id=key.tenant_id,
            user_id=key.user_id,
            actor_role=new.actor.role,
            graph_version=new.version.graph,
            prompt_version=new.version.prompt,
            trace_id=new.trace_id,
            turn_kind=new.turn_kind,
            question=new.question,
            answer=new.answer,
            tool_calls=new.tool_calls,
            outcome=new.outcome,
            created_at=datetime.now(UTC),
            entry=new.entry,
            timing=new.timing,
            manifest_version=new.manifest_version,
        )
        self.answers.append(answer)
        return answer

    async def add_signal(
        self, answer_id: str, kind: SignalKind, actor: Actor, *, subtype: str | None = None, note: str | None = None
    ) -> Signal:
        return Signal(
            signal_id=f"sig-{next(self._ids)}",
            answer_id=answer_id,
            kind=kind,
            subtype=subtype,
            source=SOURCE_OF_KIND[kind],
            actor_id=actor.user_id,
            actor_role=actor.role,
            note=note,
            created_at=datetime.now(UTC),
        )


@dataclass
class _Identity:
    role: str | None = "member"
    calls: list[str] = field(default_factory=list)

    def __call__(self, request: Request) -> dict[str, Any]:
        out: dict[str, Any] = {"tenant_id": "tenant-a", "user_id": "user-a", "user_token": "fake-token"}
        if self.role:
            out["role"] = self.role
        return out


def _recording(store: FakeStore) -> RecordingConfig:
    return RecordingConfig(store=lambda r: store, version=VERSION, trace_id_of=lambda r: None)


def _app(agent: Any, store: FakeStore, identity: _Identity | None = None, **kwargs: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=kwargs.pop("get_agent", lambda r: agent),
            verify_token=identity or _Identity(),
            agent_id=AGENT_ID,
            **({"recording": _recording(store)} | kwargs),
        ),
        prefix="/agui",
    )
    return app


def _body(text: str = RAW) -> dict[str, Any]:
    return {"threadId": "thread-1", "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": text}]}


async def _post(app: FastAPI, path: str = "run") -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/{path}", json=_body())
        assert resp.status_code == 200, resp.text
        return resp


async def _mcp(agent: Any, store: FakeStore, role: str | None = "member") -> Any:
    return await run_mcp_turn(
        agent,
        agent_id=AGENT_ID,
        identity={"tenant_id": "tenant-a", "user_id": "user-a"},
        client_thread_id="thread-1",
        message=RAW,
        recording=TurnRecording(store=store, version=VERSION, role=role, trace_id=None, entry="mcp"),
    )


@pytest.fixture
def logs() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG", format="{level} {message}")
    try:
        yield lines
    finally:
        logger.remove(sink)


def _errors(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(("ERROR", "CRITICAL"))]


def _dump(a: Answer) -> str:
    return json.dumps({k: v for k, v in vars(a).items()}, ensure_ascii=False, default=str)


# ── 驗收 1–3：三個入口，各一筆，遮蔽、引用、角色都是 agent 交的 ────────────


async def test_three_entries_merge_agent_part_into_one_row(logs: list[str]) -> None:
    """會紅：存了原文、toolCalls 只剩名稱與狀態、角色是身分的 member。"""
    store = FakeStore()
    await _post(_app(_agent(_Plan()), store))
    await _post(_app(_agent(_Plan()), store, sync_endpoint=True), "invoke")
    await _mcp(_agent(_Plan()), store)

    assert [a.entry for a in store.answers] == ["agui", "sync", "mcp"]
    for a in store.answers:
        assert a.question == MASKED
        assert a.tool_calls == CITED
        assert a.actor_role == AGENT_ROLE
        assert a.outcome == "done" and a.answer == "這是回答"
        assert RAW not in _dump(a)
    assert not any(RAW in line for line in logs)


async def test_without_agent_part_core_values_are_kept() -> None:
    """不交 agent 部分：問題取原文、toolCalls 取工具事件、角色取身分（與 v0.12.0 相同）。"""
    store = FakeStore()
    await _post(_app(_agent(_Plan(mask=False, role=None, cite=False)), store))
    (a,) = store.answers
    assert (a.question, a.tool_calls, a.actor_role) == (RAW, (), "member")


async def test_role_from_agent_when_identity_has_none(logs: list[str]) -> None:
    """身分沒有角色、agent 跑到中途才交：照寫，不記 error。"""
    store = FakeStore()
    await _post(_app(_agent(_Plan()), store, _Identity(role=None)))
    assert [a.actor_role for a in store.answers] == [AGENT_ROLE]
    assert _errors(logs) == []


async def test_no_role_anywhere_still_skips_with_error(logs: list[str]) -> None:
    """身分沒角色、agent 也沒交：照 v0.12.0 不寫、記 error。"""
    store = FakeStore()
    await _post(_app(_agent(_Plan(role=None)), store, _Identity(role=None)))
    assert store.answers == []
    assert any("缺角色" in line for line in _errors(logs))


# ── 驗收 4：不記 ─────────────────────────────────────────────────────


@pytest.mark.parametrize("identity_role", ["member", None])
async def test_record_false_writes_nothing_and_logs_no_error(identity_role: str | None, logs: list[str]) -> None:
    """會紅：寫了一筆，或（身分沒角色時）記了缺角色的 error。"""
    store = FakeStore()
    plan = _Plan(skip=True, role=None)
    await _post(_app(_agent(plan), store, _Identity(role=identity_role)))
    await _post(_app(_agent(plan), store, _Identity(role=identity_role), sync_endpoint=True), "invoke")
    await _mcp(_agent(plan), store, role=identity_role)
    assert store.answers == []
    assert _errors(logs) == []


async def test_record_false_then_exception_writes_no_failure_row(logs: list[str]) -> None:
    """入口擋下後直接拋例外：不留失敗紀錄，紀錄這邊也不記 error（串流失敗那行照舊）。"""
    store = FakeStore()
    resp = await _post(_app(_agent(_Plan(skip=True, fail=True)), store))
    assert "RUN_ERROR" in resp.text
    assert store.answers == []
    assert not [line for line in _errors(logs) if line.startswith(("ERROR [record]", "ERROR [core]"))]


# ── 驗收 5：中途失敗、取消 ───────────────────────────────────────────


async def test_failure_mid_turn_carries_part_given_so_far() -> None:
    store = FakeStore()
    resp = await _post(_app(_agent(_Plan(fail=True)), store))
    assert "RUN_ERROR" in resp.text
    (a,) = store.answers
    assert (a.outcome, a.question, a.actor_role, a.tool_calls) == ("error", MASKED, AGENT_ROLE, ())


@pytest.mark.parametrize("skip", [False, True])
async def test_cancelled_turn_is_one_failure_row_with_part_given_so_far(skip: bool, logs: list[str]) -> None:
    """中途取消：恰好一筆 cancelled，帶到取消前已交的遮蔽與角色；引用還沒交，用核心的值。
    交了 record=False 的：零筆、不記 error。"""
    store = FakeStore()
    plan = _Plan(reached=asyncio.Event(), skip=skip)
    agent = _agent(plan)
    thread_id = namespaced_thread_id(AGENT_ID, "tenant-a", "user-a", "thread-1")
    turn = TurnInput(
        agent=agent,
        thread_id=thread_id,
        run_id="run-1",
        common={"thread_id": thread_id, "binding_ref": "thread-1", "tenant_id": "tenant-a", "user_id": "user-a"},
        message=RAW,
        recording=TurnRecording(store=store, version=VERSION, role="member", trace_id=None, entry="mcp"),
        rich=True,
    )
    events = run_turn(turn)
    async for event in events:
        if event.type.value == "STEP_STARTED" and str(getattr(event, "step_name", "")).endswith("work"):
            break
    await events.aclose()  # type: ignore[attr-defined]
    for _ in range(50):
        if store.answers:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    if skip:
        assert store.answers == []
        assert _errors(logs) == []
        return
    (a,) = store.answers
    assert (a.outcome, a.question, a.actor_role, a.tool_calls) == ("cancelled", MASKED, AGENT_ROLE, ())
    assert RAW not in _dump(a)


# ── 舊接法 record_turns 也收同一份 ────────────────────────────────────


def _legacy_app(agent: Any, store: FakeStore, identity: _Identity) -> FastAPI:
    get_agent = record_turns(
        lambda r: agent, store=lambda r: store, version=VERSION, verify_token=identity, trace_id_of=lambda r: None
    )
    return _app(agent, store, identity, get_agent=get_agent, recording=None)


async def test_record_turns_merges_agent_part() -> None:
    store = FakeStore()
    await _post(_legacy_app(_agent(_Plan()), store, _Identity()))
    (a,) = store.answers
    assert (a.question, a.tool_calls, a.actor_role) == (MASKED, CITED, AGENT_ROLE)


async def test_record_turns_record_false_writes_nothing(logs: list[str]) -> None:
    store = FakeStore()
    await _post(_legacy_app(_agent(_Plan(skip=True, role=None)), store, _Identity(role=None)))
    await _post(_legacy_app(_agent(_Plan(skip=True, fail=True)), store, _Identity()))
    assert store.answers == []
    assert not [line for line in _errors(logs) if line.startswith("ERROR [record]")]


# ── 介面本身 ─────────────────────────────────────────────────────────


def test_later_submission_wins_per_field_and_unset_fields_stay() -> None:
    with collect_record_part() as bucket:
        submit_record_part(question="a", role="r1")
        submit_record_part(role="r2")
        submit_record_part(tool_calls=[{"name": "t"}])
    assert bucket.part == RecordPart(question="a", tool_calls=({"name": "t"},), role="r2", record=None)


def test_submission_outside_a_turn_is_dropped(logs: list[str]) -> None:
    submit_record_part(question="x")
    assert _errors(logs) == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"role": ""},
        {"question": 1},
        {"record": "no"},
        {"tool_calls": {"name": "t"}},
        {"tool_calls": ["t"]},
        {"tool_calls": [{"obj": object()}]},
    ],
)
def test_bad_values_raise(kwargs: dict[str, Any]) -> None:
    with collect_record_part(), pytest.raises((TypeError, ValueError)):
        submit_record_part(**kwargs)


def test_tool_calls_are_copied_at_submission() -> None:
    cited = ["doc-1"]
    with collect_record_part() as bucket:
        submit_record_part(tool_calls=[{"name": "cite", "cited": cited}])
    cited.append("doc-2")
    assert bucket.part.tool_calls == ({"name": "cite", "cited": ["doc-1"]},)


def test_nested_collection_warns(logs: list[str]) -> None:
    with collect_record_part(), collect_record_part():
        pass
    assert any(line.startswith("WARNING") and "又開一個" in line for line in logs)
