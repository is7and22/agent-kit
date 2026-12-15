"""執行核心（`dev.chat.core`）與三種入口。對照單子驗收 5、5bis、6、7，與「紀錄只寫一筆」。

假 agent：`IntentRouter` 掛一個 flow，flow 裡 `draft` 走兩次（同一節點兩步）、`reply` 回固定文字。
`draft` 每次呼叫一次帶固定 token 的假模型，`STEP_FINISHED` 的 token 才有東西可比。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import operator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import ag_ui.core as ag_ui_core
import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router
from dev.chat.core import Detail, RecordingConfig, TurnRecording, jsonable
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.mcp_entry import progress_from_context, run_mcp_turn
from dev.chat.record import record_turns
from dev.chat.state import ChatState
from dev.manifest import Manifest, build_manifest
from dev.record import Actor, AgentVersion, Answer, NewAnswer, Signal, SignalKind
from dev.record.model import SOURCE_OF_KIND

AGENT_ID = "demo"
VERSION = AgentVersion(graph="graph-v1", prompt="prompt-v1")
SECRET = "secret-xyz"
IN_TOKENS, OUT_TOKENS = 7, 3

LABELS = """\
[groups.router]
label = "分派"

[groups.work]
label = "處理"

[nodes.intercept_turn]
label = "攔截"
domain = "共用"
group = "router"

[nodes.intercept_reply]
label = "攔截回覆"
domain = "共用"
group = "router"

[nodes.classify_intent]
label = "判斷意圖"
domain = "共用"
group = "router"

[nodes.confirm_client_tool_calls]
label = "確認工具呼叫"
domain = "共用"
group = "router"

[nodes.answer]
label = "回答流程"
domain = "示範"
group = "work"

[nodes."answer:draft"]
label = "擬稿"
domain = "示範"
group = "work"

[nodes."answer:reply"]
label = "回覆"
domain = "示範"
group = "work"
emits = ["user"]

[routes.route_after_intercept]
label = "攔截了嗎？"

[routes.route]
label = "走哪個流程？"

[routes.route_after_flow]
label = "流程結束後？"

[routes.again]
label = "再擬一次？"
"""


class _UsageModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "fake-usage"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        msg = AIMessage(
            content="草稿",
            usage_metadata={"input_tokens": IN_TOKENS, "output_tokens": OUT_TOKENS, "total_tokens": IN_TOKENS + OUT_TOKENS},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])


class _State(ChatState, total=False):
    drafts: Annotated[list[str], operator.add]


@dataclass
class _Behaviour:
    """`fail`：第二次擬稿丟含 SECRET 的例外。`seen`：節點收到的輸入與回傳，對 `ACTIVITY_SNAPSHOT`。"""

    fail: bool = False
    seen: list[tuple[str, Any, Any]] = field(default_factory=list)


def _flow(behaviour: _Behaviour) -> Any:
    async def draft(state: _State) -> dict[str, Any]:
        n = len(state.get("drafts") or [])
        if behaviour.fail and n == 1:
            raise RuntimeError(SECRET)
        await _UsageModel().ainvoke("q")
        out = {"drafts": [f"稿{n + 1}"]}
        behaviour.seen.append(("answer/draft", dict(state), out))
        return out

    @text_reply_node
    async def reply(state: _State) -> dict[str, Any]:
        out = {"messages": [AIMessage(content="這是回答")]}
        behaviour.seen.append(("answer/reply", dict(state), out))
        return out

    def again(state: _State) -> str:
        return "draft" if len(state.get("drafts") or []) < 2 else "reply"

    builder = StateGraph(_State)
    builder.add_node("draft", draft)
    builder.add_node("reply", reply)
    builder.add_edge(START, "draft")
    builder.add_conditional_edges("draft", again, ["draft", "reply"])
    builder.add_edge("reply", END)
    return builder.compile()


def _agent(behaviour: _Behaviour) -> IntentRouter:
    return IntentRouter(flows={"answer": _flow(behaviour)}, default_flow="answer", checkpointer=MemorySaver())


def _manifest(tmp_path: Path, agent: IntentRouter) -> Manifest:
    path = tmp_path / "node_labels.toml"
    path.write_text(LABELS, encoding="utf-8")
    return build_manifest(agent, labels=path, id=AGENT_ID, name="示範", examples=["問一題"])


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


def _verify(request: Request) -> dict[str, Any]:
    return {
        "tenant_id": "tenant-a",
        "user_id": "user-a",
        "user_token": "fake-token",
        "role": request.headers.get("x-role", "member"),
    }


def _detail_by_role(identity: dict[str, Any], entry: str | None) -> Detail:
    """示範判斷：只看身分。入口只拿來記錄，不放寬級別。"""
    return {"operator": Detail.FULL, "editor": Detail.CONTENT}.get(identity.get("role", ""), Detail.STATUS)


def _recording(store: FakeStore) -> RecordingConfig:
    return RecordingConfig(store=lambda r: store, version=VERSION, trace_id_of=lambda r: r.headers.get("x-trace-id"))


def _app(agent: Any, **router_kwargs: Any) -> FastAPI:
    app = FastAPI()
    app.state.agent = agent
    app.include_router(
        build_copilot_router(
            get_agent=router_kwargs.pop("get_agent", lambda r: r.app.state.agent),
            verify_token=_verify,
            agent_id=AGENT_ID,
            entry_of=lambda r: r.headers.get("x-entry"),
            **router_kwargs,
        ),
        prefix="/agui",
    )
    return app


def _body(text: str = "問一題", thread: str = "thread-1") -> dict[str, Any]:
    return {"threadId": thread, "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": text}]}


async def _stream(app: FastAPI, headers: dict[str, str] | None = None, **body: Any) -> list[dict[str, Any]]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=_body(**body), headers=headers or {})
        assert resp.status_code == 200
        return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


async def _invoke(app: FastAPI, headers: dict[str, str] | None = None, **body: Any) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/invoke", json=_body(**body), headers=headers or {})
        assert resp.status_code == 200, resp.text
        return dict(resp.json())


# `@ag-ui/client` 收事件時照 schema 剝掉事件上認不得的欄位（`[ag-ui][enforce]`），沒有選項關。
# 這裡照同一規則只留各事件型別宣告的欄位：留下來的才是前端拿得到的。欄位清單取自 Python 的
# ag-ui-protocol，與 JS client 的 schema 版本不同，是近似。
_DECLARED: dict[str, set[str]] = {
    cls.model_fields["type"].default.value: {f.alias or name for name, f in cls.model_fields.items()}
    for cls in vars(ag_ui_core).values()
    if isinstance(cls, type) and issubclass(cls, ag_ui_core.BaseEvent) and "type" in cls.model_fields
    and isinstance(cls.model_fields["type"].default, ag_ui_core.EventType)
}


def _as_js_client(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in e.items() if k in _DECLARED[e["type"]]} for e in events]


def _types(events: list[dict[str, Any]]) -> list[str]:
    return [e["type"] for e in events]


def _steps(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == kind]


# ── 驗收 5 ──────────────────────────────────────────────────────────


async def test_stream_events_steps_and_record_agree(tmp_path: Path) -> None:
    agent = _agent(_Behaviour())
    manifest = _manifest(tmp_path, agent)
    store = FakeStore()
    sent = await _stream(
        _app(agent, manifest=manifest, recording=_recording(store), sync_endpoint=True),
        headers={"x-trace-id": "trace-1"},
    )
    # 額外欄位只在 metadata，不在事件本身留第二份；metadata 不用協定保留的 `ag-ui` 鍵
    assert set(sent[0]) == {"type", "threadId", "runId", "metadata"}
    for e in sent:
        if e["type"] in ("STEP_STARTED", "STEP_FINISHED"):
            assert set(e) == {"type", "stepName", "metadata"}, e
        if "metadata" in e:
            assert "ag-ui" not in e["metadata"]
    # 以下全部只讀 JS client 留得下來的欄位
    events = _as_js_client(sent)
    types = _types(events)

    assert types[0] == "RUN_STARTED" and events[0]["metadata"] == {"version": manifest.version}
    assert types[-1] == "RUN_FINISHED"
    assert "TEXT_MESSAGE_CONTENT" in types
    assert types.index("STEP_STARTED") < types.index("TEXT_MESSAGE_CONTENT")

    started, finished = _steps(events, "STEP_STARTED"), _steps(events, "STEP_FINISHED")
    for s in started:
        assert set(s["metadata"]) == {"stepIndex", "startedAt"}
        datetime.fromisoformat(s["metadata"]["startedAt"])
    node_ids = {n.id for n in manifest.nodes}
    # 每一步一對、`stepIndex` 從 1 連號、`stepName` 是 manifest 節點 id
    assert [s["metadata"]["stepIndex"] for s in started] == list(range(1, len(started) + 1))
    assert sorted(f["metadata"]["stepIndex"] for f in finished) == [s["metadata"]["stepIndex"] for s in started]
    by_index = {s["metadata"]["stepIndex"]: s for s in started}
    for f in finished:
        assert f["stepName"] == by_index[f["metadata"]["stepIndex"]]["stepName"]
        assert f["metadata"]["status"] == "success"
        assert "errorCode" not in f["metadata"]
    assert {s["stepName"] for s in started} <= node_ids
    drafts = [s["metadata"]["stepIndex"] for s in started if s["stepName"] == "answer/draft"]
    assert len(drafts) == 2 and drafts[0] != drafts[1]
    assert {"answer", "answer/reply", "classify_intent"} <= {s["stepName"] for s in started}
    # 每個 STEP_FINISHED 出現在對應的 STEP_STARTED 之後
    for f in finished:
        assert events.index(by_index[f["metadata"]["stepIndex"]]) < events.index(f)

    # 事件不帶中文標籤
    labels = {n.metadata.label for n in manifest.nodes} | {g.label for g in manifest.groups}
    step_text = json.dumps([*started, *finished], ensure_ascii=False)
    assert not any(label in step_text for label in labels)

    # 紀錄：一筆，帶 version；STEP_FINISHED 的數字就是紀錄的耗時摘要
    assert len(store.answers) == 1
    answer = store.answers[0]
    assert answer.manifest_version == manifest.version and answer.entry == "agui"
    assert answer.timing is not None
    recorded = [(n.node, n.duration_ms, n.model_calls, n.input_tokens, n.output_tokens) for n in answer.timing.nodes]
    from_steps = [
        (f["stepName"], f["metadata"]["durationMs"], f["metadata"]["modelCalls"], f["metadata"]["inputTokens"], f["metadata"]["outputTokens"])
        for f in sorted(finished, key=lambda f: f["metadata"]["stepIndex"])
        if f["stepName"] != "answer"  # 只包住子圖的外層節點不進摘要（同 TurnTimingCollector.summary）
    ]
    assert from_steps == recorded
    assert [r for r in recorded if r[0] == "answer/draft"] == [
        ("answer/draft", r[1], 1, IN_TOKENS, OUT_TOKENS) for r in recorded if r[0] == "answer/draft"
    ]

    result = events[-1]["result"]
    assert result["status"] == "success"
    assert result["outcome"] == "done" == answer.outcome
    assert result["version"] == manifest.version
    assert result["stepCount"] == len(started)
    assert result["totalMs"] == answer.timing.total_ms
    assert result["modelCalls"] == 2
    assert (result["inputTokens"], result["outputTokens"]) == (2 * IN_TOKENS, 2 * OUT_TOKENS)
    assert result["answerId"] == answer.answer_id and result["traceId"] == "trace-1"


async def test_node_error_closes_step_with_code_then_run_error(tmp_path: Path) -> None:
    agent = _agent(_Behaviour(fail=True))
    manifest = _manifest(tmp_path, agent)
    store = FakeStore()
    sent = await _stream(_app(agent, manifest=manifest, recording=_recording(store)), headers={"x-trace-id": "trace-1"})
    events = _as_js_client(sent)

    raw = json.dumps(events, ensure_ascii=False)
    assert SECRET not in raw and "Traceback" not in raw
    assert events[-1]["type"] == "RUN_ERROR"
    started, finished = _steps(events, "STEP_STARTED"), _steps(events, "STEP_FINISHED")
    assert sorted(f["metadata"]["stepIndex"] for f in finished) == [s["metadata"]["stepIndex"] for s in started]  # 全部配對
    failed = [f for f in finished if f["metadata"]["status"] == "error"]
    assert [f["stepName"] for f in failed if f["stepName"] == "answer/draft"] == ["answer/draft"]
    draft_fail = next(f for f in failed if f["stepName"] == "answer/draft")
    assert draft_fail["metadata"]["errorCode"] == "RuntimeError"
    assert set(draft_fail) == {"type", "stepName", "metadata"}
    assert set(draft_fail["metadata"]) == {
        "stepIndex",
        "status",
        "durationMs",
        "modelCalls",
        "inputTokens",
        "outputTokens",
        "errorCode",
    }
    assert all(events.index(f) < len(events) - 1 for f in finished)  # 都在 RUN_ERROR 之前
    # RUN_ERROR 的額外欄位也只在 metadata：送出原文只有標準欄位，剝完後 metadata 帶齊
    assert set(sent[-1]) == {"type", "message", "metadata"}
    assert events[-1]["metadata"] == {"stepCount": len(started), "version": manifest.version, "traceId": "trace-1"}
    assert len(store.answers) == 1 and store.answers[0].outcome == "error"


async def test_without_manifest_events_are_unchanged() -> None:
    """既有接法（沒給 manifest）：沒有 STEP 事件，RUN_FINISHED 不多 result，紀錄照舊由 record_turns 寫。"""
    events = await _stream(_app(_agent(_Behaviour())))
    types = _types(events)
    assert "STEP_STARTED" not in types and "ACTIVITY_SNAPSHOT" not in types
    assert set(events[0]) == {"type", "threadId", "runId"}
    assert "result" not in events[-1]


# ── 驗收 5bis ───────────────────────────────────────────────────────


def _snapshots(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _steps(events, "ACTIVITY_SNAPSHOT")


async def _run_level(tmp_path: Path, role: str | None, *, inject: bool = True, entry: str | None = None) -> tuple[
    list[dict[str, Any]], _Behaviour
]:
    behaviour = _Behaviour()
    agent = _agent(behaviour)
    headers = {}
    if role:
        headers["x-role"] = role
    if entry:
        headers["x-entry"] = entry
    kwargs: dict[str, Any] = {"manifest": _manifest(tmp_path, agent)}
    if inject:
        kwargs["detail_of"] = _detail_by_role
    return await _stream(_app(agent, **kwargs), headers=headers), behaviour


async def test_status_level_has_no_snapshots(tmp_path: Path) -> None:
    events, _ = await _run_level(tmp_path, "member")
    assert _snapshots(events) == []
    assert _steps(events, "STEP_STARTED")


async def test_content_level_only_emits_nodes(tmp_path: Path) -> None:
    events, behaviour = await _run_level(tmp_path, "editor")
    snaps = _snapshots(events)
    assert snaps, "內容級要送 emits 節點的產出"
    assert {s["content"]["stepName"] for s in snaps} == {"answer/reply"}
    assert {s["activityType"] for s in snaps} == {"step_result"}
    (reply,) = [out for name, _, out in behaviour.seen if name == "answer/reply"]
    assert snaps[0]["content"]["data"] == jsonable(reply)


async def test_full_level_every_step_input_and_result(tmp_path: Path) -> None:
    events, behaviour = await _run_level(tmp_path, "operator")
    snaps = _snapshots(events)
    started = _steps(events, "STEP_STARTED")
    pairs = {(s["content"]["stepIndex"], s["activityType"]) for s in snaps}
    for step in started:
        assert (step["metadata"]["stepIndex"], "step_input") in pairs
        assert (step["metadata"]["stepIndex"], "step_result") in pairs
    # 內容等於 tasks 給的：子圖節點收到的 state 與回傳值（節點自己記下來對）
    for name, received, returned in behaviour.seen:
        indexes = [s["metadata"]["stepIndex"] for s in started if s["stepName"] == name]
        inputs = [s["content"]["data"] for s in snaps if s["activityType"] == "step_input" and s["content"]["stepIndex"] in indexes]
        results = [s["content"]["data"] for s in snaps if s["activityType"] == "step_result" and s["content"]["stepIndex"] in indexes]
        assert jsonable(received) in inputs
        assert jsonable(returned) in results


async def test_no_detail_of_means_status(tmp_path: Path) -> None:
    events, _ = await _run_level(tmp_path, "operator", inject=False)
    assert _snapshots(events) == []


async def test_status_identity_with_playground_entry_gets_no_snapshots(tmp_path: Path) -> None:
    events, _ = await _run_level(tmp_path, "member", entry="playground")
    assert _snapshots(events) == []
    assert _steps(events, "STEP_STARTED")


async def test_detail_of_failure_falls_back_to_status(tmp_path: Path) -> None:
    agent = _agent(_Behaviour())

    def broken(identity: dict[str, Any], entry: str | None) -> str:
        raise RuntimeError("judge down")

    events = await _stream(_app(agent, manifest=_manifest(tmp_path, agent), detail_of=broken))
    assert _snapshots(events) == []
    assert events[-1]["type"] == "RUN_FINISHED"


async def test_detail_of_receives_identity_and_entry(tmp_path: Path) -> None:
    agent = _agent(_Behaviour())
    seen: list[tuple[str, str | None]] = []

    async def judge(identity: dict[str, Any], entry: str | None) -> str:
        seen.append((identity["role"], entry))
        return "status"

    await _stream(
        _app(agent, manifest=_manifest(tmp_path, agent), detail_of=judge),
        headers={"x-entry": "playground", "x-role": "member"},
    )
    assert seen == [("member", "playground")]


# ── 驗收 6 ──────────────────────────────────────────────────────────


async def test_three_entries_write_one_row_each_with_same_fields(tmp_path: Path) -> None:
    """同一個假 agent（同一份 flow 定義；每個入口一個新的 checkpointer，三輪才都是第一輪）。"""
    store = FakeStore()
    headers = {"x-trace-id": "trace-1"}

    agent = _agent(_Behaviour())
    manifest = _manifest(tmp_path, agent)
    streamed = await _stream(_app(agent, manifest=manifest, recording=_recording(store)), headers=headers)

    agent = _agent(_Behaviour())
    synced = await _invoke(_app(agent, manifest=manifest, recording=_recording(store), sync_endpoint=True), headers=headers)

    agent = _agent(_Behaviour())
    via_mcp = await run_mcp_turn(
        agent,
        agent_id=AGENT_ID,
        identity=_verify(_FakeRequest()),
        client_thread_id="thread-1",
        message="問一題",
        manifest=manifest,
        recording=TurnRecording(store=store, version=VERSION, role="member", trace_id="trace-1", entry="mcp"),
    )

    assert [a.entry for a in store.answers] == ["agui", "sync", "mcp"]

    def comparable(a: Answer) -> dict[str, Any]:
        d = {k: v for k, v in vars(a).items() if k not in ("answer_id", "created_at", "entry", "timing")}
        d["timing_nodes"] = [n.node for n in a.timing.nodes] if a.timing else None
        d["timing_usage"] = [(n.model_calls, n.input_tokens, n.output_tokens) for n in a.timing.nodes] if a.timing else None
        return d

    rows = [comparable(a) for a in store.answers]
    assert rows[0] == rows[1] == rows[2]
    assert rows[0]["manifest_version"] == manifest.version

    stream_text = "".join(e["delta"] for e in streamed if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert stream_text == "這是回答"
    assert synced["text"] == stream_text == via_mcp.text
    assert synced["outcome"] == "done" == via_mcp.outcome
    assert synced["version"] == manifest.version == via_mcp.version
    assert synced["traceId"] == "trace-1" == via_mcp.trace_id
    assert synced["answerId"] == store.answers[1].answer_id
    assert via_mcp.answer_id == store.answers[2].answer_id
    assert synced["status"] == "success" and synced["threadId"] == "thread-1"


async def test_invoke_is_not_mounted_by_default(tmp_path: Path) -> None:
    transport = httpx.ASGITransport(app=_app(_agent(_Behaviour())))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/invoke", json=_body())
    assert resp.status_code == 404


async def test_invoke_reports_errors_without_leaking(tmp_path: Path) -> None:
    agent = _agent(_Behaviour(fail=True))
    store = FakeStore()
    manifest = _manifest(tmp_path, agent)
    result = await _invoke(
        _app(agent, manifest=manifest, recording=_recording(store), sync_endpoint=True), headers={"x-trace-id": "trace-1"}
    )
    assert result["status"] == "error" and result["outcome"] == "error"
    # 同步入口從 RUN_ERROR.metadata 讀回這三個值
    assert (result["stepCount"] > 0, result["version"], result["traceId"]) == (True, manifest.version, "trace-1")
    assert SECRET not in json.dumps(result, ensure_ascii=False)
    assert len(store.answers) == 1


async def test_record_turns_plus_core_recording_writes_once(tmp_path: Path) -> None:
    """舊接法（record_turns）與核心紀錄同時接：核心拆掉外層，只寫一筆。"""
    store = FakeStore()
    agent = _agent(_Behaviour())
    get_agent = record_turns(
        lambda r: r.app.state.agent,
        store=lambda r: store,
        version=VERSION,
        verify_token=_verify,
        trace_id_of=lambda r: None,
    )
    await _stream(_app(agent, get_agent=get_agent, manifest=_manifest(tmp_path, agent), recording=_recording(store)))
    assert len(store.answers) == 1
    assert store.answers[0].manifest_version is not None


class _FakeRequest:
    headers: dict[str, str] = {}


# ── 驗收 7 ──────────────────────────────────────────────────────────


async def test_mcp_progress_increments_and_stops(tmp_path: Path) -> None:
    agent = _agent(_Behaviour())
    sent: list[tuple[str | int, float, str]] = []

    async def send(token: str | int, progress: float, message: str) -> None:
        sent.append((token, progress, message))

    result = await run_mcp_turn(
        agent,
        agent_id=AGENT_ID,
        identity=_verify(_FakeRequest()),
        client_thread_id="thread-1",
        message="問一題",
        manifest=_manifest(tmp_path, agent),
        progress_token="tok-1",
        send_progress=send,
    )
    assert result.text == "這是回答"
    assert sent, "帶了 progressToken 要送進度"
    assert [p for _, p, _ in sent] == [float(i) for i in range(1, len(sent) + 1)]
    assert {t for t, _, _ in sent} == {"tok-1"}
    assert len(sent) == 2 * result.step_count
    assert sent[0][2].endswith(" started") and sent[-1][2].endswith(" success")
    count = len(sent)
    await asyncio.sleep(0.05)
    assert len(sent) == count


async def test_mcp_without_token_sends_nothing(tmp_path: Path) -> None:
    agent = _agent(_Behaviour())
    sent: list[Any] = []

    async def send(token: str | int, progress: float, message: str) -> None:
        sent.append(progress)

    await run_mcp_turn(
        agent,
        agent_id=AGENT_ID,
        identity=_verify(_FakeRequest()),
        client_thread_id="thread-1",
        message="問一題",
        manifest=_manifest(tmp_path, agent),
        progress_token=None,
        send_progress=send,
    )
    assert sent == []


def test_progress_from_context_reads_mcp_context_shape() -> None:
    class _Meta:
        progressToken = "tok-9"

    class _ReqCtx:
        meta = _Meta()

    class _Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def send_progress_notification(self, **kwargs: Any) -> None:
            self.calls.append(kwargs)

    class _Ctx:
        request_context = _ReqCtx()
        session = _Session()

    token, send = progress_from_context(_Ctx())
    assert token == "tok-9" and send is not None
    asyncio.run(send(token, 1.0, "x started"))
    assert _Ctx.session.calls == [{"progress_token": "tok-9", "progress": 1.0, "message": "x started"}]

    class _NoToken:
        class request_context:  # noqa: N801
            meta = None

        session = _Session()

    assert progress_from_context(_NoToken()) == (None, None)


# MCP Python SDK v2（mcp 2.3.0 實測）：工具的 Context 由 `ServerRequestContext` 建，`meta` 是
# `_extract_meta` 從線上 `params._meta` 驗出的 dict，鍵是 `progress_token`，不是物件屬性。
# session 用替身：真的 ServerSession 要整條傳輸才建得起來，這裡只看它收到的呼叫。


class _RecordingSession:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send_progress_notification(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def _sdk_context(params: dict[str, Any], session: _RecordingSession) -> Any:
    from mcp.server.context import ServerRequestContext
    from mcp.server.mcpserver.context import Context
    from mcp.server.runner import _extract_meta

    request_context = ServerRequestContext(
        session=session,  # type: ignore[arg-type]
        lifespan_context={},
        protocol_version="2025-06-18",
        method="tools/call",
        params=params,
        meta=_extract_meta(params),
    )
    return Context(request_context=request_context)


async def test_mcp_progress_with_sdk_v2_context_dict_meta(tmp_path: Path) -> None:
    session = _RecordingSession()
    ctx = _sdk_context({"name": "ask", "arguments": {}, "_meta": {"progressToken": "tok-v2"}}, session)
    assert isinstance(ctx.request_context.meta, dict), "SDK v2 的 meta 是 dict，替身形狀要跟著改"

    token, send = progress_from_context(ctx)
    assert token == "tok-v2" and send is not None
    agent = _agent(_Behaviour())
    result = await run_mcp_turn(
        agent,
        agent_id=AGENT_ID,
        identity=_verify(_FakeRequest()),
        client_thread_id="thread-1",
        message="問一題",
        manifest=_manifest(tmp_path, agent),
        progress_token=token,
        send_progress=send,
    )
    assert len(session.calls) == 2 * result.step_count > 0
    assert {c["progress_token"] for c in session.calls} == {"tok-v2"}
    assert [c["progress"] for c in session.calls] == [float(i) for i in range(1, len(session.calls) + 1)]


def test_progress_from_context_sdk_v2_without_token_or_outside_request() -> None:
    from mcp.server.mcpserver.context import Context

    session = _RecordingSession()
    assert progress_from_context(_sdk_context({"name": "ask", "arguments": {}}, session)) == (None, None)
    assert progress_from_context(_sdk_context({"name": "ask", "_meta": {"other": 1}}, session)) == (None, None)
    assert progress_from_context(Context()) == (None, None), "請求外的 Context 取屬性會丟 ValueError，不能漏出來"


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"progress_token": 7}, 7),
        ({"progressToken": "wire-key"}, "wire-key"),
        ({"progress_token": True}, None),
        ({}, None),
    ],
)
def test_progress_from_context_dict_meta_keys(meta: dict[str, Any], expected: str | int | None) -> None:
    class _Ctx:
        class request_context:  # noqa: N801
            pass

        session = _RecordingSession()

    _Ctx.request_context.meta = meta  # type: ignore[attr-defined]
    token, send = progress_from_context(_Ctx())
    assert token == expected
    assert (send is None) == (expected is None)


def test_identity_without_tenant_is_rejected() -> None:
    with pytest.raises(ValueError):
        asyncio.run(
            run_mcp_turn(
                _agent(_Behaviour()),
                agent_id=AGENT_ID,
                identity={"user_id": "user-a"},
                client_thread_id="thread-1",
                message="問一題",
            )
        )


# ── 取消與舊接法 ────────────────────────────────────────────────────


async def test_cancelled_core_turn_is_recorded_once(tmp_path: Path) -> None:
    """核心串流到一半被關掉：紀錄恰好一筆 cancelled。"""
    from dev.chat.core import TurnInput, TurnRecording, run_turn
    from dev.chat.agui import namespaced_thread_id

    agent = _agent(_Behaviour())
    store = FakeStore()
    thread_id = namespaced_thread_id(AGENT_ID, "tenant-a", "user-a", "thread-1")
    turn = TurnInput(
        agent=agent,
        thread_id=thread_id,
        run_id="run-1",
        common={"thread_id": thread_id, "binding_ref": "thread-1", "tenant_id": "tenant-a", "user_id": "user-a"},
        message="問一題",
        manifest=_manifest(tmp_path, agent),
        recording=TurnRecording(store=store, version=VERSION, role="member", trace_id=None, entry="agui"),
    )
    events = run_turn(turn)
    async for event in events:
        if event.type.value == "STEP_STARTED":
            break
    await events.aclose()  # type: ignore[attr-defined]
    for _ in range(20):
        if store.answers:
            break
        await asyncio.sleep(0.01)
    assert [a.outcome for a in store.answers] == ["cancelled"]


class _LegacyAgent:
    """自己實作的 ChatAgent，送了名叫 step、outcome 的事件：舊接法下照舊轉成 CUSTOM。"""

    async def astream_events(self, message: str | None, **kwargs: Any) -> Any:
        assert "stream_steps" not in kwargs
        yield {"event": "step", "data": json.dumps({"n": 1})}
        yield {"event": "outcome", "data": json.dumps({"id": "x"})}
        yield {"event": "done", "data": "{}"}

    async def aresume_events(self, decision: Any, **kwargs: Any) -> Any:
        yield {"event": "done", "data": "{}"}


async def test_legacy_event_names_pass_through_without_manifest() -> None:
    events = await _stream(_app(_LegacyAgent()))
    customs = [e["name"] for e in events if e["type"] == "CUSTOM"]
    assert customs == ["step", "outcome"]
