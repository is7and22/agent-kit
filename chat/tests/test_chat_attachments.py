"""使用者訊息的附檔（`dev.chat.attachments`）：提問只有文字，附檔由節點取，三個入口一致。"""

from __future__ import annotations

import asyncio
import base64
import itertools
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router, namespaced_thread_id
from dev.chat.attachments import Attachment, current_attachments, split_user_content
from dev.chat.core import RecordingConfig, TurnInput, TurnRecording, collect_turn, run_turn
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.intent_classifier import IntentResult
from dev.chat.mcp_entry import run_mcp_turn
from dev.chat.record import record_turns
from dev.chat.state import ChatState
from dev.record import AgentVersion, Answer, NewAnswer, TurnKind

AGENT_ID = "demo"
VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
B64 = base64.b64encode("假的文件內容".encode()).decode()
DOCUMENT = {
    "type": "document",
    "source": {"type": "data", "value": B64, "mimeType": "application/pdf"},
    "metadata": {"filename": "fake.pdf"},
}
EXPECTED = Attachment("data", B64, "application/pdf", "fake.pdf")
CONTENT = [{"type": "text", "text": "請看"}, DOCUMENT, {"type": "text", "text": "這份檔案"}]
IDENTITY = {"tenant_id": "tenant-a", "user_id": "user-a", "role": "member"}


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
        )
        self.answers.append(answer)
        return answer


class Agent:
    """一個 flow 的 `IntentRouter`，記下節點每一輪看到的訊息與附檔。"""

    def __init__(self, classifier: Any = None) -> None:
        self.seen: list[tuple[list[str], tuple[Attachment, ...], bool | None]] = []
        self.saver = MemorySaver()

        @text_reply_node
        async def reply(state: ChatState) -> dict[str, Any]:
            humans = [str(m.content) for m in state["messages"] if isinstance(m, HumanMessage)]
            self.seen.append((humans, current_attachments(), state.get("agent_initiated")))
            return {"messages": [AIMessage(content="這是回答")]}

        builder = StateGraph(ChatState)
        builder.add_node("reply", reply)
        builder.add_edge(START, "reply")
        builder.add_edge("reply", END)
        self.router = IntentRouter(flows={"main": builder.compile()}, default_flow="main", checkpointer=self.saver, intent_classifier=classifier)


def _app(agent: Any, store: FakeStore) -> FastAPI:
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent,
            verify_token=lambda r: dict(IDENTITY),
            agent_id=AGENT_ID,
            recording=RecordingConfig(store=lambda r: store, version=VERSION, trace_id_of=lambda r: None),
            sync_endpoint=True,
        ),
        prefix="/agui",
    )
    return app


async def _post(app: FastAPI, content: Any, path: str = "run") -> httpx.Response:
    body = {"threadId": "thread-1", "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": content}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(f"/agui/agent/{AGENT_ID}/{path}", json=body)


def _assert_one_turn(agent: Agent, store: FakeStore) -> None:
    """會紅：仍把整段 `json.dumps` 當提問（base64 進訊息、紀錄與 checkpoint），或節點拿不到附檔。"""
    assert agent.seen == [(["請看這份檔案"], (EXPECTED,), False)]
    (a,) = store.answers
    assert (a.question, a.turn_kind) == ("請看這份檔案", TurnKind.MESSAGE)
    assert B64 not in json.dumps(vars(a), ensure_ascii=False, default=str)
    assert B64 not in repr(agent.saver.storage) + repr(agent.saver.writes) + repr(agent.saver.blobs)


@pytest.mark.parametrize("path", ["run", "invoke"])
async def test_router_splits_text_and_document(path: str) -> None:
    agent, store = Agent(), FakeStore()
    resp = await _post(_app(agent.router, store), CONTENT, path)
    assert resp.status_code == 200, resp.text
    _assert_one_turn(agent, store)
    assert current_attachments() == ()


async def test_mcp_passes_attachments_and_defaults_to_empty() -> None:
    agent, store = Agent(), FakeStore()
    text, attachments = split_user_content(CONTENT)

    async def ask(**extra: Any) -> None:
        await run_mcp_turn(
            agent.router,
            agent_id=AGENT_ID,
            identity=IDENTITY,
            client_thread_id="thread-1",
            message=text,
            recording=TurnRecording(store, VERSION, "member", None, "mcp"),  # type: ignore[arg-type]  # 測試替身
            **extra,
        )

    await ask(attachments=attachments)
    _assert_one_turn(agent, store)
    await ask()
    assert agent.seen[1][1] == ()


async def test_run_turn_passes_attachments() -> None:
    agent, store = Agent(), FakeStore()
    text, attachments = split_user_content(CONTENT)
    thread_id = namespaced_thread_id(AGENT_ID, "tenant-a", "user-a", "thread-1")
    turn = TurnInput(
        agent=agent.router,
        thread_id=thread_id,
        run_id="run-1",
        common={"thread_id": thread_id, "binding_ref": "thread-1", "tenant_id": "tenant-a", "user_id": "user-a"},
        message=text,
        attachments=attachments,
        recording=TurnRecording(store, VERSION, "member", None, None),  # type: ignore[arg-type]  # 測試替身
    )
    await collect_turn(run_turn(turn))
    _assert_one_turn(agent, store)


@pytest.mark.parametrize("text", ["一般提問", '[{"type": "text", "text": "長得像陣列的字串"}]'])
async def test_plain_string_is_unchanged(text: str) -> None:
    agent, store = Agent(), FakeStore()
    assert (await _post(_app(agent.router, store), text)).status_code == 200
    assert agent.seen == [([text], (), False)]
    assert [a.question for a in store.answers] == [text]


async def test_next_turn_does_not_see_previous_attachments() -> None:
    agent, store = Agent(), FakeStore()
    app = _app(agent.router, store)
    await _post(app, CONTENT)
    await _post(app, "下一句")
    assert [seen[1] for seen in agent.seen] == [(EXPECTED,), ()]


@pytest.mark.parametrize("legacy", [False, True])
async def test_document_only_is_still_a_user_turn(legacy: bool) -> None:
    """只傳檔沒打字：不是 agent 主動開場（會重跑開場白）。舊接法 `record_turns` 記的種類相同。"""
    agent, store = Agent(), FakeStore()
    if legacy:
        app = FastAPI()
        app.include_router(
            build_copilot_router(
                get_agent=record_turns(
                    lambda r: agent.router,
                    store=lambda r: store,  # type: ignore[arg-type,return-value]  # 測試替身
                    version=VERSION,
                    verify_token=lambda r: dict(IDENTITY),
                    trace_id_of=lambda r: None,
                ),
                verify_token=lambda r: dict(IDENTITY),
                agent_id=AGENT_ID,
            ),
            prefix="/agui",
        )
    else:
        app = _app(agent.router, store)
    assert (await _post(app, [DOCUMENT])).status_code == 200
    assert agent.seen == [([""], (EXPECTED,), False)]
    assert [(a.question, a.turn_kind) for a in store.answers] == [("", TurnKind.MESSAGE)]


async def test_document_only_does_not_call_classifier() -> None:
    """會紅：拿空字串去呼叫分類模型（有的供應商不收，整輪失敗）。"""
    asked: list[str] = []

    class Classifier:
        async def classify(self, text: str) -> IntentResult:
            asked.append(text)
            return IntentResult(name="main", confidence=1.0)

    agent, store = Agent(Classifier()), FakeStore()
    app = _app(agent.router, store)
    await _post(app, [DOCUMENT])
    assert asked == [] and agent.seen[0][1] == (EXPECTED,)
    await _post(app, CONTENT)
    assert asked == ["請看這份檔案"]


@pytest.mark.parametrize("other", [{"resume": {"confirmed": True}}, {"tool_results": [{"tool_call_id": "c1", "content": "ok"}]}])
async def test_resume_and_tool_result_turns_have_no_attachments(other: dict[str, Any]) -> None:
    seen: list[tuple[Attachment, ...]] = []

    class Plain:
        async def astream_events(self, message: str | None, **kwargs: Any) -> Any:
            seen.append(current_attachments())
            yield {"event": "done", "data": "{}"}

        async def aresume_events(self, decision: object, **kwargs: Any) -> Any:
            seen.append(current_attachments())
            yield {"event": "done", "data": "{}"}

        async def pending_interrupts(self, thread_id: str) -> list[str]:
            return ["i1"]

    turn = TurnInput(
        agent=Plain(), thread_id="t", run_id="r", common={}, attachments=(EXPECTED,), answered=frozenset({"i1"}), **other
    )
    await collect_turn(run_turn(turn))
    assert seen == [()]
    assert turn.turn_kind is not TurnKind.MESSAGE


async def test_concurrent_turns_and_sync_nodes_see_only_their_own() -> None:
    seen: dict[str, tuple[Attachment, ...]] = {}
    started = 0
    all_started = asyncio.Event()

    async def gate(state: ChatState) -> dict[str, Any]:
        nonlocal started
        started += 1
        if started == 4:
            all_started.set()
        await all_started.wait()
        return {}

    def read(state: ChatState) -> dict[str, Any]:  # 同步節點在執行緒池跑
        seen[str(state["messages"][-1].content)] = current_attachments()
        return {}

    builder = StateGraph(ChatState)
    builder.add_node("gate", gate)
    builder.add_node("read", read)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", "read")
    builder.add_edge("read", END)
    router = IntentRouter(flows={"main": builder.compile()}, default_flow="main", checkpointer=MemorySaver())

    files = {f"q{i}": (Attachment("url", f"https://example.test/{i}"),) if i % 2 else () for i in range(4)}
    await asyncio.wait_for(
        asyncio.gather(
            *(
                run_mcp_turn(
                    router, agent_id=AGENT_ID, identity=IDENTITY, client_thread_id=q, message=q, attachments=a
                )
                for q, a in files.items()
            )
        ),
        timeout=10,
    )
    assert seen == files


async def test_bad_content_is_422_without_echoing_it() -> None:
    agent, store = Agent(), FakeStore()
    bad = {"type": "document", "source": {"type": "data", "value": B64}}
    resp = await _post(_app(agent.router, store), [{"type": "text", "text": "看"}, bad])
    assert resp.status_code == 422
    assert "第 2 項" in resp.json()["detail"] and B64 not in resp.text
    assert (agent.seen, store.answers) == ([], [])


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        (
            {"type": "document", "source": {"type": "url", "value": "https://example.test/a.pdf"}, "filename": "a.pdf"},
            Attachment("url", "https://example.test/a.pdf", None, "a.pdf"),
        ),
        (
            {"type": "document", "source": {"type": "file", "value": "file-fake", "provider": "fake-vendor"}},
            Attachment("file", "file-fake", provider="fake-vendor"),
        ),
    ],
)
def test_url_and_file_sources(part: dict[str, Any], expected: Attachment) -> None:
    assert split_user_content([part]) == ("", (expected,))


IMAGE = {"type": "image", "source": {"type": "data", "value": B64, "mimeType": "image/png"}}


def test_unsupported_part_is_skipped_when_something_else_remains() -> None:
    assert split_user_content([{"type": "text", "text": "看圖"}, IMAGE]) == ("看圖", ())


@pytest.mark.parametrize(
    "content",
    [
        [],
        [IMAGE],
        ["不是物件"],
        [{"type": "text"}],
        [{"type": "document"}],
        [{"type": "document", "source": {"type": "data", "value": "", "mimeType": "application/pdf"}}],
        [{"type": "document", "source": {"type": "other", "value": "x"}}],
    ],
)
def test_malformed_content_raises(content: list[Any]) -> None:
    with pytest.raises(ValueError, match="content"):
        split_user_content(content)


def test_repr_hides_content() -> None:
    assert B64 not in repr(EXPECTED)
