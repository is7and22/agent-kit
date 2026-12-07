"""`dev.chat.agui`：協議轉換（純函式）與 router 的掛載、認證、分派、歷史端點。

graph 本身由其他測試覆蓋；這裡只驗 AG-UI 這一層。
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import pytest
from ag_ui.core import BaseEvent, CustomEvent, RunFinishedEvent, RunStartedEvent
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

import dev.chat.agui as agui_mod
from dev.chat.agui import AguiAgent, build_copilot_router, encode_sse, extract_resume, to_agui_events
from dev.chat.declare import Checkpoint, implements, text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState

IDENTITY = {"tenant_id": "tenant-1", "user_id": "user-1", "user_token": "test-token"}


# ── 示範 agent ─────────────────────────────────────────────────────────


@text_reply_node
@implements(Checkpoint.STATE_MANAGEMENT)
async def _echo_node(state: ChatState) -> dict[str, Any]:
    # resume 一個沒暫停過的 thread 時圖會從頭跑、messages 是空的
    last = state["messages"][-1].content if state["messages"] else ""
    return {"messages": [AIMessage(content=f"echo: {last}")]}


@text_reply_node
@implements(Checkpoint.STATE_MANAGEMENT)
async def _ask_node(state: ChatState) -> dict[str, Any]:
    interrupt({"type": "confirm_card", "payload": {}})
    return {"messages": [AIMessage(content="ok")]}


def _ask_agent() -> IntentRouter:
    builder = StateGraph(ChatState)
    builder.add_node("ask", _ask_node)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    return IntentRouter(
        flows={"ask": builder.compile()},
        default_flow="ask",
        checkpointer=MemorySaver(),
        confidence_threshold=0.5,
    )


def _echo_agent(checkpointer: MemorySaver | None = None) -> IntentRouter:
    builder = StateGraph(ChatState)
    builder.add_node("echo", _echo_node)
    builder.add_edge(START, "echo")
    builder.add_edge("echo", END)
    return IntentRouter(
        flows={"echo": builder.compile()},
        default_flow="echo",
        checkpointer=checkpointer or MemorySaver(),
        confidence_threshold=0.5,
    )


# ── 映射：純函式 ───────────────────────────────────────────────────────


async def _drain(events: AsyncIterator[BaseEvent]) -> list[dict[str, Any]]:
    """還原成前端收到的 JSON：經過 encode_sse，才驗得到 camelCase 欄位名。"""
    return [json.loads(encode_sse(ev)["data"]) async for ev in events]


async def _src(items: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
    for i in items:
        yield i


async def test_text_chunks_get_message_boundaries() -> None:
    got = await _drain(
        to_agui_events(
            _src(
                [
                    {"event": "text", "data": json.dumps({"chunk": "你"})},
                    {"event": "text", "data": json.dumps({"chunk": "好"})},
                    {"event": "done", "data": "{}"},
                ]
            ),
            thread_id="t1",
            run_id="r1",
        )
    )
    assert [e["type"] for e in got] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    assert got[0] == {"type": "RUN_STARTED", "threadId": "t1", "runId": "r1"}
    assert got[1]["role"] == "assistant"
    # 同一則訊息共用一個 messageId，否則客戶端會畫成多則
    assert len({e["messageId"] for e in got if "messageId" in e}) == 1
    assert "".join(e["delta"] for e in got if e["type"] == "TEXT_MESSAGE_CONTENT") == "你好"
    assert got[-1] == {"type": "RUN_FINISHED", "threadId": "t1", "runId": "r1", "outcome": {"type": "success"}}


async def test_tool_only_turn_emits_no_empty_message() -> None:
    """START 要等第一塊文字真的到才發，否則只有工具事件的回合會留下一則空訊息。"""
    got = await _drain(
        to_agui_events(
            _src([{"event": "tool", "data": json.dumps({"name": "search"})}, {"event": "done", "data": "{}"}]),
            thread_id="t1",
            run_id="r1",
        )
    )
    assert [e["type"] for e in got] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert got[1] == {"type": "CUSTOM", "name": "tool", "value": {"name": "search"}}


async def test_interrupt_is_a_terminal_event() -> None:
    """來源 yield interrupt 後就結束、不發 done；這裡把它翻成 RUN_FINISHED{outcome: interrupt}。"""
    payload = {"type": "choice_list", "payload": {"items": [{"id": "c1"}]}}
    got = await _drain(
        to_agui_events(
            _src(
                [
                    {"event": "text", "data": json.dumps({"chunk": "請選一項"})},
                    {"event": "interrupt", "data": json.dumps(payload)},
                ]
            ),
            thread_id="t1",
            run_id="r1",
        )
    )
    assert got[-1]["type"] == "RUN_FINISHED"
    outcome = got[-1]["outcome"]
    assert outcome["type"] == "interrupt"
    (interrupt,) = outcome["interrupts"]
    assert set(interrupt) == {"id", "reason", "metadata"}
    assert interrupt["reason"] == "input_required"  # 路由提示，不是卡片型別
    assert interrupt["metadata"] == payload  # 外殼整包進 metadata，不拆開
    assert [e["type"] for e in got].count("TEXT_MESSAGE_END") == 1


async def test_non_dict_interrupt_payload_is_wrapped() -> None:
    got = await _drain(to_agui_events(_src([{"event": "interrupt", "data": "[1, 2]"}]), thread_id="t", run_id="r"))
    assert got[-1]["outcome"]["interrupts"][0]["metadata"] == {"payload": [1, 2]}


async def test_error_becomes_run_error() -> None:
    got = await _drain(
        to_agui_events(_src([{"event": "error", "data": json.dumps({"message": "boom"})}]), thread_id="t1", run_id="r1")
    )
    assert got[-1] == {"type": "RUN_ERROR", "message": "boom"}


async def test_client_tool_call_maps_to_tool_call_events() -> None:
    call = {"id": "call-1", "name": "updateField", "args": {"field": "名稱"}}
    got = await _drain(
        to_agui_events(
            _src(
                [
                    {"event": "client_tool_call", "data": json.dumps(call)},
                    {"event": "client_tool_call", "data": json.dumps(call)},  # 重複的要略過
                    {"event": "done", "data": "{}"},
                ]
            ),
            thread_id="t",
            run_id="r",
        )
    )
    assert [e["type"] for e in got] == [
        "RUN_STARTED",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "RUN_FINISHED",
    ]
    start = got[1]
    assert start["toolCallId"] == "call-1"
    assert start["toolCallName"] == "updateField"
    assert start["parentMessageId"].startswith("msg-")
    assert json.loads(got[2]["delta"]) == {"field": "名稱"}
    assert got[3] == {"type": "TOOL_CALL_END", "toolCallId": "call-1"}


async def test_source_ending_without_done_still_terminates_the_run() -> None:
    got = await _drain(
        to_agui_events(_src([{"event": "text", "data": json.dumps({"chunk": "半句"})}]), thread_id="t1", run_id="r1")
    )
    assert [e["type"] for e in got][-2:] == ["TEXT_MESSAGE_END", "RUN_FINISHED"]


async def test_source_raising_mid_stream_still_terminates_the_run() -> None:
    async def boom() -> AsyncIterator[dict[str, Any]]:
        yield {"event": "text", "data": json.dumps({"chunk": "x"})}
        raise RuntimeError("graph exploded")

    got = await _drain(to_agui_events(boom(), thread_id="t1", run_id="r1"))
    assert [e["type"] for e in got][-2:] == ["TEXT_MESSAGE_END", "RUN_ERROR"]
    assert "graph exploded" in got[-1]["message"]


# ── resume 的線材形狀 ──────────────────────────────────────────────────


def test_extract_resume_unwraps_the_agui_array() -> None:
    """resume 是陣列且 payload 只在 resolved 時存在；原樣回傳的話節點讀不到自己的鍵。"""
    body = {"resume": [{"interruptId": "int-1", "status": "resolved", "payload": {"choiceId": "c1"}}]}
    assert extract_resume(body) == {"choiceId": "c1"}


def test_extract_resume_maps_cancelled_without_node_semantics() -> None:
    assert extract_resume({"resume": [{"interruptId": "int-1", "status": "cancelled"}]}) == {"cancelled": True}


def test_extract_resume_rejects_multiple_entries() -> None:
    with pytest.raises(HTTPException) as e:
        extract_resume(
            {
                "resume": [
                    {"interruptId": "a", "status": "resolved", "payload": {}},
                    {"interruptId": "b", "status": "resolved", "payload": {}},
                ]
            }
        )
    assert e.value.status_code == 422


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"resume": {"choiceId": "c1"}}, {"choiceId": "c1"}),
        # v0.2 起不收 forwardedProps.command.resume：那是繞過 interruptId 比對的旁路
        ({"forwardedProps": {"command": {"resume": {"confirmed": True}}}}, None),
        ({"messages": []}, None),
        ({"resume": []}, None),
    ],
)
def test_extract_resume_other_shapes(body: dict[str, Any], expected: object) -> None:
    assert extract_resume(body) == expected


# ── Router ─────────────────────────────────────────────────────────────


def _app(
    *,
    verify: Callable[[Request], dict[str, Any]] = lambda r: dict(IDENTITY),
    bind: Any = None,
    with_history: bool = False,
    resolve_decisions: Any = None,
) -> FastAPI:
    app = FastAPI()
    app.state.checkpointer = MemorySaver()
    app.state.agent = _echo_agent(app.state.checkpointer)
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.agent,
            verify_token=verify,
            agent_id="demo",
            agent_description="示範助手",
            verify_thread_binding=bind,
            get_checkpointer=(lambda r: r.app.state.checkpointer) if with_history else None,
            resolve_decisions=resolve_decisions,
        ),
        prefix="/agui",
    )
    return app


def _run(client: TestClient, thread: str = "t1", agent: str = "demo", **extra: Any) -> Any:
    return client.post(
        f"/agui/agent/{agent}/run",
        json={"threadId": thread, "messages": [{"role": "user", "content": "嗨"}], **extra},
    )


def test_info_declares_interrupt_capability() -> None:
    """沒有這個旗標，客戶端會退回舊的 on_interrupt 路徑。"""
    body = TestClient(_app()).get("/agui/info").json()
    assert body["agents"]["demo"] == {"description": "示範助手", "capabilities": {"interrupts": True}}


def test_run_streams_agui_events() -> None:
    resp = _run(TestClient(_app()))
    assert resp.status_code == 200
    assert "RUN_STARTED" in resp.text and "echo: 嗨" in resp.text and "RUN_FINISHED" in resp.text


def test_run_rejects_when_token_verification_fails() -> None:
    def reject(_request: Request) -> dict[str, Any]:
        raise HTTPException(status_code=401, detail="no")

    assert _run(TestClient(_app(verify=reject))).status_code == 401


@pytest.mark.parametrize("identity", [{}, {"tenant_id": "t"}, {"user_id": "u"}, {"tenant_id": "", "user_id": "u"}])
def test_run_refuses_identity_without_tenant_or_user(identity: dict[str, Any]) -> None:
    """缺身分不退回預設值：那會讓所有缺身分的呼叫者共用一格命名空間。"""
    assert _run(TestClient(_app(verify=lambda r: identity))).status_code == 401


def test_run_requires_thread_id() -> None:
    resp = TestClient(_app()).post("/agui/agent/demo/run", json={"messages": [{"role": "user", "content": "hi"}]})
    assert resp.status_code == 422


def test_sse_wire_format_uses_lf_separators() -> None:
    """`@ag-ui/client` 只用 /\\n\\n/ 切事件塊；分隔符含 CR 的話整條串流會黏成一塊。

    斷言對象是原始位元組：用解析後的事件斷言的測試對這個問題無感。
    """
    raw = _run(TestClient(_app()), thread="wire-1").content.decode("utf-8")
    assert "\r\n" not in raw
    blocks = [b for b in raw.split("\n\n") if b.strip()]
    assert blocks
    for block in blocks:
        payloads = [ln[len("data:") :].lstrip() for ln in block.split("\n") if ln.startswith("data:")]
        assert payloads, f"事件塊沒有 data 行：{block!r}"
        json.loads("\n".join(payloads))


def test_resume_accepts_the_same_kwargs_as_a_normal_run() -> None:
    """run 與 resume 用同一包參數呼叫 agent；從 HTTP 進去才驗得到實際的呼叫點。

    v0.2 起 resume 要對上正在等的卡片，所以先跑出一張卡片、拿串流裡的 id 回送。
    """
    app = _app()
    app.state.agent = _ask_agent()
    client = TestClient(app)
    first = [
        json.loads(ln[len("data:") :]) for ln in _run(client, thread="resume-kwargs").text.split("\n") if ln.startswith("data:")
    ]
    (pending,) = first[-1]["outcome"]["interrupts"]
    resp = _run(
        client,
        thread="resume-kwargs",
        resume=[{"interruptId": pending["id"], "status": "resolved", "payload": {"confirmed": True}}],
        context=[{"description": "目前畫面", "value": "設定頁"}],
        tools=[{"name": "updateField", "description": "改一格"}],
    )
    assert resp.status_code == 200, resp.text
    assert "unexpected keyword argument" not in resp.text
    assert "RUN_ERROR" not in resp.text


def test_agui_module_does_not_load_other_subpackages() -> None:
    """機制層不依賴轉接層與評估層。在獨立行程驗，避免被同一輪其他測試的 import 汙染。"""
    code = (
        "import sys, dev.chat.agui;"
        "print(','.join(sorted(m for m in sys.modules if m.startswith(('dev.infra', 'dev.eval', 'langfuse')))))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


# ── callbacks 注入 ─────────────────────────────────────────────────────


class _SpyAgent:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _done(self) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "done", "data": "{}"}

    def astream_events(self, message: str | None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(("run", {"message": message, **kwargs}))
        return self._done()

    def aresume_events(self, decision: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(("resume", {"decision": decision, **kwargs}))
        return self._done()

    async def pending_interrupts(self, thread_id: str) -> list[str]:
        # v0.2 的 resume 要對上正在等的卡片；測試替身回下面 resume 帶的那個 id
        return ["i"]


@pytest.mark.parametrize("callbacks", [(), ("handler-a", "handler-b")])
def test_callbacks_are_passed_through_on_run_and_resume(callbacks: tuple[Any, ...]) -> None:
    spy = _SpyAgent()
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: spy,
            verify_token=lambda r: dict(IDENTITY),
            agent_id="demo",
            callbacks=list(callbacks),
        ),
        prefix="/agui",
    )
    client = TestClient(app)
    _run(client)
    _run(client, resume=[{"interruptId": "i", "status": "resolved", "payload": {"ok": True}}])

    assert [kind for kind, _ in spy.calls] == ["run", "resume"]
    for _, kwargs in spy.calls:
        assert list(kwargs["callbacks"]) == list(callbacks)
        assert kwargs["tenant_id"] == "tenant-1"
        assert kwargs["user_token"] == "test-token"
        assert kwargs["binding_ref"] == "t1"
    assert spy.calls[1][1]["decision"] == {"ok": True}


# ── 綁定驗證 ───────────────────────────────────────────────────────────


def test_binding_rejection_never_touches_the_agent() -> None:
    touched: list[str] = []

    async def reject(identity: dict[str, Any], client_thread: str) -> None:
        raise HTTPException(status_code=403, detail="not yours")

    app = _app(bind=reject)
    real_agent = app.state.agent

    class _Tripwire:
        def __getattr__(self, name: str) -> Any:
            touched.append(name)
            return getattr(real_agent, name)

    app.state.agent = _Tripwire()
    assert _run(TestClient(app, raise_server_exceptions=False)).status_code == 403
    assert touched == []


def test_binding_verifier_receives_the_raw_client_value() -> None:
    """驗證器要拿前端原樣給的值去查歸屬；拿到雜湊後的 thread id 就查不了。

    這條釘住「綁定驗證在命名空間化之前」的順序：順序寫反時它會紅。
    """
    seen: dict[str, Any] = {}

    async def capture(identity: dict[str, Any], client_thread: str) -> None:
        seen["thread"] = client_thread
        seen["identity"] = identity

    _run(TestClient(_app(bind=capture)), thread="resource-1234")
    assert seen["thread"] == "resource-1234"
    assert seen["identity"]["user_id"] == "user-1"


def test_no_binding_verifier_means_no_verification() -> None:
    assert _run(TestClient(_app())).status_code == 200


# ── 同一個 prefix 上多掛 agent ────────────────────────────────────────


def _multi_app(*, primary_bind: Any = None, extra_bind: Any = None) -> FastAPI:
    app = FastAPI()
    app.state.primary = _echo_agent()
    app.state.second = _echo_agent()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.primary,
            verify_token=lambda r: dict(IDENTITY),
            agent_id="primary",
            verify_thread_binding=primary_bind,
            extra_agents={
                "second": AguiAgent(
                    get_agent=lambda r: r.app.state.second,
                    description="第二個助手",
                    verify_thread_binding=extra_bind,
                ),
            },
        ),
        prefix="/agui",
    )
    return app


def test_info_lists_every_registered_agent() -> None:
    body = TestClient(_multi_app()).get("/agui/info").json()
    assert set(body["agents"]) == {"primary", "second"}
    assert all(a["capabilities"]["interrupts"] is True for a in body["agents"].values())


def test_unknown_agent_is_404_when_multiple_registered() -> None:
    assert _run(TestClient(_multi_app()), agent="nonexistent").status_code == 404


def test_single_agent_mode_keeps_permissive_dispatch() -> None:
    """單 agent 時路徑上的 id 對不上仍用那一個，避免既有客戶端送錯 id 就整個 404。"""
    assert _run(TestClient(_app()), agent="totally-wrong").status_code == 200


def test_run_namespaces_with_the_dispatched_agent_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """攔下實際的呼叫：只驗純函式會區分 agent，證明不了 run 有把分派到的 id 傳進去。"""
    seen: list[str] = []
    original = agui_mod.namespaced_thread_id

    def spy(agent: str, tenant: str, user: str, client_thread_id: str) -> str:
        seen.append(agent)
        return original(agent, tenant, user, client_thread_id)

    monkeypatch.setattr(agui_mod, "namespaced_thread_id", spy)
    client = TestClient(_multi_app())
    _run(client, thread="same", agent="second")
    _run(client, thread="same", agent="primary")
    assert seen == ["second", "primary"]


def test_binding_verification_is_per_agent() -> None:
    called: list[str] = []

    async def primary_bind(identity: dict[str, Any], client_thread: str) -> None:
        called.append(client_thread)

    client = TestClient(_multi_app(primary_bind=primary_bind))
    _run(client, thread="t-second", agent="second")
    assert called == []
    _run(client, thread="t-primary", agent="primary")
    assert called == ["t-primary"]


def test_duplicate_agent_id_raises() -> None:
    agent = _echo_agent()
    with pytest.raises(ValueError, match="dup"):
        build_copilot_router(
            get_agent=lambda r: agent,
            verify_token=lambda r: dict(IDENTITY),
            agent_id="dup",
            extra_agents={"dup": AguiAgent(get_agent=lambda r: agent)},
        )


# ── 對話歷史：從 router 進去 ──────────────────────────────────────────
#
# 每一層都要有一條測試從那一層的入口進去：只測 ThreadHistoryReader 的話，
# router 沒把 checkpointer 接上時路由永遠 404，而測試照樣全綠。


def _history(client: TestClient, **params: str) -> Any:
    return client.get("/agui/agent/demo/history", params=params)


def test_history_route_is_reachable_when_checkpointer_is_wired() -> None:
    r = _history(TestClient(_app(with_history=True)), threadId="t-1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"threadId", "messages", "resolvedDecisions", "pendingInterrupt"}
    assert body["threadId"] == "t-1"


def test_history_returns_messages_of_a_finished_run() -> None:
    client = TestClient(_app(with_history=True))
    _run(client, thread="t-hist")
    messages = _history(client, threadId="t-hist").json()["messages"]
    assert [m["content"] for m in messages] == ["嗨", "echo: 嗨"]


def test_history_is_404_when_the_agent_has_no_checkpointer() -> None:
    assert _history(TestClient(_app(with_history=False)), threadId="t-1").status_code == 404


def test_history_requires_thread_id() -> None:
    assert _history(TestClient(_app(with_history=True))).status_code == 422


def test_history_runs_the_binding_check_like_run_does() -> None:
    seen: list[str] = []

    async def bind(identity: dict[str, Any], client_thread: str) -> None:
        seen.append(client_thread)
        raise HTTPException(status_code=403, detail="not yours")

    r = _history(TestClient(_app(with_history=True, bind=bind)), threadId="someone-elses")
    assert r.status_code == 403
    assert seen == ["someone-elses"]


def test_history_uses_the_injected_decision_resolver() -> None:
    app = _app(with_history=True, resolve_decisions=lambda slots: [{"kind": "probe", "answer": "x"}])
    assert _history(TestClient(app), threadId="t-1").json()["resolvedDecisions"] == [{"kind": "probe", "answer": "x"}]


def test_history_decisions_default_to_empty_without_a_resolver() -> None:
    assert _history(TestClient(_app(with_history=True)), threadId="t-1").json()["resolvedDecisions"] == []


async def test_unserializable_event_ends_the_stream_with_run_error() -> None:
    """agent 送出不可序列化的值時，串流以 RUN_ERROR 收尾，不是無聲斷線。"""
    from dev.chat.agui import _encoded

    async def events():
        yield RunStartedEvent(thread_id="t", run_id="r")
        yield CustomEvent(name="x", value={"bad": object()})
        yield RunFinishedEvent(thread_id="t", run_id="r")

    frames = [json.loads(f["data"]) async for f in _encoded(events())]
    assert [f["type"] for f in frames] == ["RUN_STARTED", "RUN_ERROR"]


def _foreign_decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
    """模擬 slowapi 的 `Limiter.limit` 在 FastAPI < 0.123.5 看起來的樣子。

    舊版 FastAPI 從原函式取簽名（字串標註），卻用 wrapper 的 `__globals__` 解析；新版
    先 `inspect.unwrap` 才取，所以用 `functools.wraps` 的裝飾器在新版重現不出來。這裡
    直接給 `__signature__`、不留 `__wrapped__`，在任何版本都是「簽名來自原函式、名字
    在 wrapper 的模組裡找」。wrapper 的模組有 `Request`（slowapi 的也有），沒有
    `EventSourceResponse`。
    """
    namespace: dict[str, Any] = {"fn": fn}
    exec(  # noqa: S102 — 刻意造一個 __globals__ 不是 agui 的 wrapper
        "from starlette.requests import Request\n"
        "async def wrapper(*args, **kwargs):\n"
        "    return await fn(*args, **kwargs)\n",
        namespace,
    )
    assert "EventSourceResponse" not in namespace
    wrapper: Any = namespace["wrapper"]
    wrapper.__signature__ = inspect.signature(fn)
    return cast("Callable[..., Any]", wrapper)


def _paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


def test_openapi_builds_when_run_is_wrapped_by_a_foreign_decorator() -> None:
    """`rate_limit` 可以是任何裝飾器；wrapper 的 `__globals__` 不含本模組的名字時，
    `/openapi.json` 與 `/docs` 不能 500。`/run` 照常不算數，問題只在文件頁浮現。"""
    app = FastAPI()
    app.state.checkpointer = MemorySaver()
    app.state.agent = _echo_agent(app.state.checkpointer)
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: r.app.state.agent,
            verify_token=lambda r: dict(IDENTITY),
            agent_id="demo",
            rate_limit=_foreign_decorator,
        ),
        prefix="/agui",
    )
    assert "/agui/agent/{requested_agent_id}/run" in _paths(app)
    assert _run(TestClient(app)).status_code == 200


def test_openapi_paths_without_rate_limit_are_unchanged() -> None:
    assert _paths(_app()) == {
        "/agui/info",
        "/agui/agent/{requested_agent_id}/run",
        "/agui/agent/{requested_agent_id}/history",
    }
