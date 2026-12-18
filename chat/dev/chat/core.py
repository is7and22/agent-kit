"""執行核心：跑一次問答，產生 AG-UI 事件流；紀錄在這裡寫一次。

串流（`build_copilot_router` 的 `/run`）、同步（`/invoke`）、MCP（`dev.chat.mcp_entry`）三種入口
都只把請求轉成 `TurnInput`、把 `run_turn` 的事件轉成自己的輸出，入口裡沒有呼叫圖、組回答、
寫紀錄的程式。

## 事件

| 事件 | 帶什麼 |
|---|---|
| `RUN_STARTED` | 接了 manifest 時 `metadata.version`（之後的事件不再重複帶） |
| `STEP_STARTED` | `stepName`（manifest 節點 id，子圖內 `外層/內層`）；`metadata` 是 `{stepIndex, startedAt}`（`stepIndex` 是這一輪第幾步，從 1 起） |
| `STEP_FINISHED` | `stepName`；`metadata` 是 `{stepIndex, status, durationMs, modelCalls, inputTokens, outputTokens, errorCode?, toolCalls?, effect?}`（`toolCalls` 是工具節點這一步的 `[{name, target?}]`，`effect` 是 LangChain middleware 真的起作用時的結果種類）（`status` 是 `success`、`error`、`interrupted`、`cancelled`；`errorCode` 只在失敗時有，是例外類別名，不帶內文與堆疊） |
| `ACTIVITY_SNAPSHOT` | 依分級送；`activityType` 是 `step_input` 或 `step_result`，`content` 是 `{stepName, stepIndex, data}` |
| 文字、工具呼叫、`CUSTOM` | 同 `to_agui_events` |
| `RUN_FINISHED` | `outcome` 照 AG-UI（成功或中斷）；`result` 是 `{status, outcome, totalMs, modelCalls, inputTokens, outputTokens, stepCount, version?, answerId?, traceId?}` |
| `RUN_ERROR` | `metadata` 是 `{stepCount, version?, traceId?}` |

STEP、`RUN_STARTED`、`RUN_ERROR` 的其餘欄位放各事件的 `metadata`，不放事件本身：JS 的 `@ag-ui/client` 會剝掉
事件上它認不得的欄位，`metadata` 是協定留給呼叫端的開放物件，轉送後還在（`ag-ui` 這個鍵保留給協定，
不用）。`RUN_FINISHED` 的 AG-UI `outcome` 欄已有固定型別，所以摘要放 `result`。事件一律不帶中文標籤，標籤由前端查 manifest。

每一步的開始與結果取自 LangGraph 的 `tasks` 串流（agent 有 `streams_steps` 屬性時帶
`stream_steps=True` 給它）；耗時與 token 取自同一輪的 `TurnTimingCollector`，與寫進紀錄的耗時
摘要是同一份資料。節點丟例外、被中斷或這一輪被取消時，還開著的步驟在終結事件前一律補
`STEP_FINISHED`。接了 manifest 時只送 manifest 裡有的節點。

## 分級（只影響串流入口）

| 級 | 多送什麼 |
|---|---|
| `status`（預設） | 不送 `ACTIVITY_SNAPSHOT` |
| `content` | manifest 標了 `emits` 的節點，結果送一則 `step_result` |
| `full` | 每一步的輸入（`step_input`）與結果（`step_result`） |

級別由項目注入的 `detail_of(identity, entry)` 決定，沒注入、回了認不得的值或丟例外一律 `status`。
入口是請求帶的、用戶端改得了，判斷要看身分。

## outcome

agent 送 `{"event": "outcome", "data": {"id": "<結果種類>"}}` 宣告這一輪的結果種類（manifest 的
`outcomes`）；沒宣告時是終結的種類：`done`、`interrupt`、`error`、`cancelled`、`incomplete`，
或 `limit_reached`（上限類 middleware 擋下迴圈、kit 用已有的結果收尾，見 `dev.chat.react_loop`；或整段對話到上限，見 `dev.chat.thread_context`；
是哪一個上限看那一步 `STEP_FINISHED.metadata.effect` 與紀錄 `timing.nodes[].effect`）。紀錄的 `outcome` 欄與 `RUN_FINISHED.result.outcome` 是同一個值。

## agent 交的紀錄部分

節點用 `dev.chat.record_part.submit_record_part` 交出要存的問題、回答、工具呼叫明細、角色、依據、追問、自訂明細、這一輪記不記。
暫存在這裡開（三個入口同一條路），整輪跑完寫紀錄時合併，同一欄位以 agent 交的為準。
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from ag_ui.core import (
    ActivitySnapshotEvent,
    BaseEvent,
    CustomEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunStartedEvent,
    StepFinishedEvent,
    StepStartedEvent,
)
from langgraph.errors import GraphInterrupt
from loguru import logger
from pydantic_core import to_jsonable_python

from dev.chat.agui import AguiTranslator, ResumeRejected, _guarded_resume, _pending_interrupts, _with_interrupt_ids
from dev.chat.attachments import Attachment, provide_attachments
from dev.chat.declare.flywheel_signal import collect_pending_signals
from dev.chat.record import (
    ANSWER_RECORDED_EVENT,
    _new_collector,
    _observe,
    _RecordingAgent,
    _Turn,
    decision_draft,
    log_missing,
    role_from_identity,
    write_turn,
)
from dev.chat.react_loop import LIMIT_EFFECTS, LIMIT_REACHED
from dev.chat.record_part import collect_record_part
from dev.record import AgentVersion, RecordStore, TurnKind

if TYPE_CHECKING:
    from fastapi import Request

    from dev.chat.agui import ChatAgent
    from dev.chat.turn_timing import TurnTimingCollector
    from dev.manifest import Manifest
    from dev.record import NodeTiming, TurnTiming

OUTCOME_EVENT = "outcome"
STEP_EVENT = "step"


class Detail(StrEnum):
    """串流入口的詳細程度。見模組 docstring。"""

    STATUS = "status"
    CONTENT = "content"
    FULL = "full"


DetailOf = Callable[[Mapping[str, Any], str | None], "Detail | str | Awaitable[Detail | str]"]


async def resolve_detail(detail_of: DetailOf | None, identity: Mapping[str, Any], entry: str | None) -> Detail:
    """`detail_of` 的結果；沒注入、認不得、丟例外一律 `STATUS`（預設放錯會把中間內容給到一般使用者）。"""
    if detail_of is None:
        return Detail.STATUS
    try:
        chosen = detail_of(identity, entry)
        if inspect.isawaitable(chosen):
            chosen = await chosen
        return Detail(chosen)
    except Exception:  # noqa: BLE001 — 判斷失敗退回最少的那一級
        logger.exception("[core] detail_of 失敗或回了認不得的值，這一輪用 status")
        return Detail.STATUS


@dataclass(frozen=True)
class TurnRecording:
    """這一輪寫紀錄要的東西，入口在請求當下取好（追蹤 context 那時還在）。"""

    store: RecordStore
    version: AgentVersion
    role: str | None
    trace_id: str | None
    entry: str | None


@dataclass(frozen=True)
class RecordingConfig:
    """`build_copilot_router(recording=...)`：每一輪由核心寫一筆回答。

    - `store(request)`：回 `dev.record.RecordStore`
    - `version`：這個 agent 目前的 graph 與提示詞版本
    - `trace_id_of(request)`：這一輪的 trace id，取不到回 `None`
    - `role_of(identity)`：從已驗身分取角色，預設讀 `identity["role"]`
    """

    store: Callable[[Request], RecordStore]
    version: AgentVersion
    trace_id_of: Callable[[Request], str | None]
    role_of: Callable[[Mapping[str, Any]], str | None] = role_from_identity

    def resolve(self, request: Request, identity: Mapping[str, Any], entry: str | None) -> TurnRecording | None:
        try:
            return TurnRecording(
                store=self.store(request),
                version=self.version,
                role=self.role_of(identity),
                trace_id=self.trace_id_of(request),
                entry=entry,
            )
        except Exception:  # noqa: BLE001 — 注入的函式失敗不能中斷對話
            logger.exception("[core] 取紀錄設定、角色或 trace id 失敗，這一輪不寫紀錄")
            return None


@dataclass
class TurnInput:
    """跑一輪要的全部輸入。`common` 是原樣交給 agent 的參數（thread_id、身分、callbacks…）。"""

    agent: ChatAgent
    thread_id: str
    run_id: str
    common: Mapping[str, Any]
    message: str | None = None
    # 使用者訊息帶的附檔，節點用 `dev.chat.attachments.current_attachments` 取；不進 `question`。
    # 只在訊息輪有效：同時給了 `resume` 或 `tool_results` 時不交給節點
    attachments: tuple[Attachment, ...] = ()
    tool_results: list[dict[str, str]] | None = None
    resume: object = None
    answered: frozenset[str] = frozenset()
    manifest: Manifest | None = None
    detail: Detail = Detail.STATUS
    recording: TurnRecording | None = None
    error_message: Callable[[BaseException], str] | None = None
    # 送步驟事件、`RUN_FINISHED.result` 等新欄位。None 時看有沒有 manifest：既有的串流接法
    # （沒給 manifest）事件與以前逐字相同；同步與 MCP 是新入口，一律 True
    rich: bool | None = None

    @property
    def rich_events(self) -> bool:
        return self.manifest is not None if self.rich is None else self.rich

    @property
    def turn_kind(self) -> TurnKind:
        if self.resume is not None:
            return TurnKind.RESUME
        if self.message or self.message_attachments:
            return TurnKind.MESSAGE
        if self.tool_results:
            return TurnKind.TOOL_RESULTS
        return TurnKind.AGENT_INITIATED

    @property
    def message_attachments(self) -> tuple[Attachment, ...]:
        return () if self.resume is not None or self.tool_results else self.attachments

    @property
    def question(self) -> str:
        if self.resume is not None:
            return json.dumps(self.resume, ensure_ascii=False, default=str)
        return self.message or ""


@dataclass(frozen=True)
class TurnResult:
    """一輪的最後結果，給同步與 MCP 入口。"""

    text: str
    status: str
    outcome: str | None
    version: str | None
    trace_id: str | None
    answer_id: str | None
    step_count: int
    interrupts: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


# ── 步驟 ────────────────────────────────────────────────────────────


def jsonable(value: Any) -> Any:
    """`tasks` 給的輸入與結果 → 可 JSON 序列化的值（訊息物件攤成 dict，認不得的用 repr）。"""
    return to_jsonable_python(value, fallback=repr)


def step_path(ns: Sequence[str], name: str) -> str:
    """`tasks` 的 namespace（`("外層:<task id>", ...)`）加節點名 → `外層/內層`。"""
    return "/".join([*(part.split(":", 1)[0] for part in ns), name])


@dataclass
class _OpenStep:
    index: int
    path: str
    occurrence: int


class _Steps:
    """把 `step` 來源事件翻成 STEP 與 ACTIVITY_SNAPSHOT 事件。事件的欄位都在這裡組。"""

    def __init__(
        self, *, run_id: str, manifest: Manifest | None, detail: Detail, collector: TurnTimingCollector | None
    ) -> None:
        self.run_id = run_id
        self.detail = detail
        self.collector = collector
        self.known = {n.id for n in manifest.nodes} if manifest is not None else None
        self.emits = {n.id for n in manifest.nodes if n.metadata.emits} if manifest is not None else set()
        self.count = 0
        self._open: dict[str, _OpenStep] = {}
        self._seen: dict[str, int] = {}
        self._summary: TurnTiming | None = None

    def handle(self, data: Mapping[str, Any]) -> list[BaseEvent]:
        name = data.get("name")
        task_id = str(data.get("id") or "")
        if not name or not task_id:
            return []
        path = step_path(data.get("ns") or (), str(name))
        if self.known is not None and path not in self.known:
            return []
        if "input" in data and "result" not in data:
            return self._start(task_id, path, data)
        return self._finish(task_id, path, data)

    def _start(self, task_id: str, path: str, data: Mapping[str, Any]) -> list[BaseEvent]:
        self.count += 1
        occurrence = self._seen.get(path, 0)
        self._seen[path] = occurrence + 1
        step = _OpenStep(self.count, path, occurrence)
        self._open[task_id] = step
        out: list[BaseEvent] = [
            StepStartedEvent(
                step_name=path,
                metadata={
                    "stepIndex": step.index,
                    "startedAt": datetime.now(UTC).isoformat(timespec="milliseconds"),
                },
            )
        ]
        if self.detail is Detail.FULL:
            out.append(self._snapshot(step, "step_input", data.get("input")))
        return out

    def _finish(self, task_id: str, path: str, data: Mapping[str, Any]) -> list[BaseEvent]:
        step = self._open.pop(task_id, None)
        if step is None:
            return []
        error = data.get("error")
        if data.get("interrupts") or isinstance(error, GraphInterrupt):
            status, code = "interrupted", None
        elif error is not None:
            status, code = "error", type(error).__name__
        else:
            status, code = "success", None
        out: list[BaseEvent] = [self._finished(step, status, code)]
        if status == "success" and (
            self.detail is Detail.FULL or (self.detail is Detail.CONTENT and step.path in self.emits)
        ):
            out.append(self._snapshot(step, "step_result", data.get("result")))
        return out

    def close_open(self, status: str) -> list[BaseEvent]:
        """還開著的步驟（中斷、例外、取消時）依開始順序補 `STEP_FINISHED`。"""
        steps = sorted(self._open.values(), key=lambda s: s.index)
        self._open.clear()
        return [self._finished(s, status, None) for s in steps]

    def _stat(self, step: _OpenStep) -> NodeTiming | None:
        runs = self.collector.node_runs() if self.collector is not None else None
        if runs is None:
            return None
        same = [r for r in runs if r.node == step.path]
        return same[step.occurrence] if step.occurrence < len(same) else None

    def _finished(self, step: _OpenStep, status: str, code: str | None) -> StepFinishedEvent:
        stat = self._stat(step)
        meta: dict[str, Any] = {
            "stepIndex": step.index,
            "status": status,
            "durationMs": stat.duration_ms if stat else None,
            "modelCalls": stat.model_calls if stat else None,
            "inputTokens": stat.input_tokens if stat else None,
            "outputTokens": stat.output_tokens if stat else None,
        }
        if code is not None:
            meta["errorCode"] = code
        if stat is not None and stat.tool_calls:
            meta["toolCalls"] = [c.to_dict() for c in stat.tool_calls]
        if stat is not None and stat.effect is not None:
            meta["effect"] = stat.effect
        return StepFinishedEvent(step_name=step.path, metadata=meta)

    def _snapshot(self, step: _OpenStep, kind: str, value: Any) -> ActivitySnapshotEvent:
        return ActivitySnapshotEvent(
            message_id=f"step-{self.run_id}-{step.index}-{kind}",
            activity_type=kind,
            content={"stepName": step.path, "stepIndex": step.index, "data": jsonable(value)},
        )

    def limit_reached(self) -> bool:
        """這一輪撞到上限：上限類 middleware 擋下迴圈（kit 已用已有的結果收尾），或整段對話到上限。"""
        summary = self.snapshot()
        return summary is not None and any(n.effect in LIMIT_EFFECTS for n in summary.nodes)

    def snapshot(self) -> TurnTiming | None:
        """這一輪的耗時摘要，只算一次：`RUN_FINISHED` 的總數與寫進紀錄的摘要用同一份。"""
        if self._summary is None and self.collector is not None:
            self._summary = self.collector.summary()
        return self._summary

    def totals(self) -> dict[str, Any]:
        summary = self.snapshot()
        if summary is None:
            return {}
        return {
            "totalMs": summary.total_ms,
            "modelCalls": sum(n.model_calls for n in summary.nodes),
            "inputTokens": sum(n.input_tokens for n in summary.nodes),
            "outputTokens": sum(n.output_tokens for n in summary.nodes),
        }


@dataclass(frozen=True)
class _Fixed:
    """把算好的摘要交給 `write_turn`（它呼叫 `timing.summary()`）。"""

    value: TurnTiming | None

    def summary(self) -> TurnTiming | None:
        return self.value


# ── 一輪 ────────────────────────────────────────────────────────────


def _recording_turn(turn: TurnInput, collector: TurnTimingCollector | None) -> _Turn | None:
    rec = turn.recording
    if rec is None:
        return None
    user_id, tenant_id = turn.common.get("user_id"), turn.common.get("tenant_id")
    if not user_id or not tenant_id or not turn.thread_id:
        log_missing(rec.role, tenant_id, user_id, turn.thread_id)
        return None
    # 角色可以等 agent 交（`dev.chat.record_part`），寫入時才檢查
    return _Turn(
        conversation_key=turn.thread_id,
        client_thread_id=str(turn.common.get("binding_ref") or ""),
        tenant_id=str(tenant_id),
        user_id=str(user_id),
        role=str(rec.role) if rec.role else None,
        trace_id=rec.trace_id,
        turn_kind=turn.turn_kind,
        question=turn.question,
        entry=rec.entry,
        timing=collector,
        decision=decision_draft(turn.resume, turn.answered, datetime.now(UTC)) if turn.resume is not None else None,
    )


def _source(turn: TurnInput, agent: ChatAgent, kwargs: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    if turn.resume is not None:
        return _guarded_resume(
            agent, thread_id=turn.thread_id, answered=set(turn.answered), decision=turn.resume, common=kwargs
        )
    if turn.tool_results:
        return agent.astream_events(message=None, tool_results=turn.tool_results, **kwargs)
    # 只傳檔、沒打字：給空字串而不是 None。None 是「沒有新訊息」，停在中斷時只會重送卡片
    return agent.astream_events(message=(turn.message or "") if turn.message_attachments else turn.message, **kwargs)


def run_turn(turn: TurnInput) -> AsyncIterator[BaseEvent]:
    """跑一輪，產生 AG-UI 事件。見模組 docstring。"""
    return _with_interrupt_ids(_run(turn), turn.agent, thread_id=turn.thread_id)


async def _run(turn: TurnInput) -> AsyncIterator[BaseEvent]:  # noqa: C901 — 一輪的狀態機，拆開反而看不出順序
    agent = turn.agent
    if turn.recording is not None and isinstance(agent, _RecordingAgent):
        # 舊接法（record_turns 包過的 agent）加上核心紀錄會寫兩筆：拆掉外層，紀錄只在核心寫
        agent = agent._inner
    # 動態取值：能力檢查，沒有這個屬性的 agent 不收 stream_steps
    rich = turn.rich_events
    streams_steps = rich and bool(getattr(agent, "streams_steps", False))
    kwargs: dict[str, Any] = dict(turn.common)
    # 收集器只在用得到時接上（要寫紀錄，或有步驟要填耗時）：其餘情況 callbacks 原樣轉交
    collector = _new_collector() if turn.recording is not None or streams_steps else None
    if collector is not None and turn.manifest is not None and turn.manifest.tools:
        collector.targets = {t.name: t.target for t in turn.manifest.tools if t.target}
    if collector is not None:
        kwargs["callbacks"] = [*(kwargs.get("callbacks") or ()), collector]
    if streams_steps:
        kwargs["stream_steps"] = True

    version = turn.manifest.version if turn.manifest is not None else None
    record = _recording_turn(turn, collector)
    steps = _Steps(run_id=turn.run_id, manifest=turn.manifest, detail=turn.detail, collector=collector)
    translator = AguiTranslator(thread_id=turn.thread_id, run_id=turn.run_id, error_message=turn.error_message)
    texts: list[str] = []
    tools: list[dict[str, Any]] = []
    declared: str | None = None
    written = False

    started = translator.started()
    if rich and version is not None:
        started = started.model_copy(update={"metadata": {**(started.metadata or {}), "version": version}})
    yield started

    async def write(outcome: str, pending: list[Any], *, interrupted: bool = False) -> str | None:
        nonlocal written
        if record is None or written or turn.recording is None:
            return None
        written = True
        # 不寫的那一輪（agent 交了 record=False）不必去讀 checkpoint
        interrupt_ids = await _interrupt_ids(agent, turn) if interrupted and not part.part.skipped else []
        fixed = replace(record, timing=_Fixed(steps.snapshot())) if record.timing is not None else record
        return await write_turn(
            turn.recording.store,
            turn.recording.version,
            fixed,
            texts,
            tools,
            outcome,
            pending,
            manifest_version=version,
            part=part.part,
            interrupt_ids=interrupt_ids,
        )

    async def terminal(event: BaseEvent, pending: list[Any]) -> AsyncIterator[BaseEvent]:
        if isinstance(event, RunFinishedEvent):
            interrupted = isinstance(event.outcome, RunFinishedInterruptOutcome)
            for ev in steps.close_open("interrupted" if interrupted else "cancelled"):
                yield ev
            outcome = declared or ("interrupt" if interrupted else LIMIT_REACHED if steps.limit_reached() else "done")
            answer_id = await write(outcome, pending, interrupted=interrupted)
            if answer_id is not None:
                yield CustomEvent(name=ANSWER_RECORDED_EVENT, value={"answerId": answer_id})
            summary = {
                "status": "interrupted" if interrupted else "success",
                "outcome": outcome,
                **steps.totals(),
                "stepCount": steps.count,
                "version": version,
                "answerId": answer_id,
                "traceId": turn.recording.trace_id if turn.recording is not None else None,
            }
            if rich:
                event = event.model_copy(update={"result": {k: v for k, v in summary.items() if v is not None}})
            yield event
        else:
            for ev in steps.close_open("error"):
                yield ev
            answer_id = await write(declared or "error", pending)
            if answer_id is not None:
                yield CustomEvent(name=ANSWER_RECORDED_EVENT, value={"answerId": answer_id})
            if rich:
                meta: dict[str, Any] = {**(event.metadata or {}), "stepCount": steps.count}
                if version is not None:
                    meta["version"] = version
                if turn.recording is not None and turn.recording.trace_id:
                    meta["traceId"] = turn.recording.trace_id
                event = event.model_copy(update={"metadata": meta})
            yield event

    with (
        collect_pending_signals() as pending,
        collect_record_part() as part,
        provide_attachments(turn.message_attachments),
    ):
        try:
            async for item in _source(turn, agent, kwargs):
                name = item.get("event")
                # 只在自己要了步驟／新事件時才攔這兩個名字：舊接法下照舊交給 translator（轉成 CUSTOM）
                if name == STEP_EVENT and streams_steps:
                    data = item.get("data")
                    if isinstance(data, Mapping):
                        for ev in steps.handle(data):
                            yield ev
                    continue
                if name == OUTCOME_EVENT and rich:
                    declared = _declared_outcome(item, turn.manifest) or declared
                    continue
                if not translator.finished:
                    _observe(item, texts, tools)
                for event in translator.feed(item):
                    if isinstance(event, (RunFinishedEvent, RunErrorEvent)):
                        async for ev in terminal(event, pending):
                            yield ev
                    else:
                        yield event
        except Exception as e:  # noqa: BLE001 — 最外層：要給客戶端一個終結事件
            if isinstance(e, ResumeRejected):
                written = True  # 拒絕的續跑沒有跑圖，不寫紀錄（與 record_turns 相同）
            for event in translator.fail(e):
                if isinstance(event, RunErrorEvent):
                    async for x in terminal(event, pending):
                        yield x
                else:
                    yield event
            return
        except BaseException:
            # 客戶端斷線或服務關機：已經送出的那部分也要留紀錄；shield 讓寫入不跟著被取消
            if not written:
                try:
                    await asyncio.shield(write(declared or "cancelled", pending))
                except BaseException:  # noqa: BLE001 — 收尾中，寫不進去也要讓原本的取消繼續往外走
                    logger.warning("[core] 被取消的那一輪沒寫進紀錄 | thread={}", turn.thread_id)
            raise
        if not translator.finished:
            # 來源沒送終結事件就結束：照舊補 RUN_FINISHED，紀錄記 incomplete
            declared = declared or "incomplete"
            for event in translator.close():
                if isinstance(event, RunFinishedEvent):
                    async for ev in terminal(event, pending):
                        yield ev
                else:
                    yield event


async def _interrupt_ids(agent: ChatAgent, turn: TurnInput) -> list[str]:
    """這一輪停在的中斷卡片 id（與送給客戶端的 `RUN_FINISHED.outcome.interrupts[].id` 同一個值）。

    續答那筆的 `decision.interrupt_id` 靠它對回這一筆。只在真的要寫時讀；讀不到記 warning、留空。
    外層 `_with_interrupt_ids` 換 id 時會再讀一次，中斷那一輪多一次 checkpoint 讀取。
    """
    try:
        return list(await _pending_interrupts(agent, turn.thread_id) or ())
    except Exception:  # noqa: BLE001 — 讀不到 id 只是對不回續答那筆，回答照寫
        logger.opt(exception=True).warning("[core] 讀不到中斷 id，這一筆的 interrupt_ids 留空 | thread={}", turn.thread_id)
        return []


def _declared_outcome(item: Mapping[str, Any], manifest: Manifest | None) -> str | None:
    raw = item.get("data")
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except ValueError:
        return None
    value = data.get("id") if isinstance(data, Mapping) else None
    if not value:
        return None
    if manifest is not None and manifest.outcomes is not None and value not in {o.id for o in manifest.outcomes}:
        logger.warning("[core] agent 宣告的 outcome 不在 manifest 的 outcomes 裡 | outcome={}", value)
    return str(value)


async def collect_turn(events: AsyncIterator[BaseEvent]) -> TurnResult:
    """收完一輪的事件，回最後結果。同步與 MCP 入口用它，不另外跑圖。"""
    texts: list[str] = []
    answer_id: str | None = None
    result: dict[str, Any] = {}
    interrupts: list[dict[str, Any]] = []
    error: str | None = None
    status = "incomplete"
    step_count = 0
    version: str | None = None
    async for event in events:
        kind = getattr(event, "type", None)
        value = kind.value if kind is not None else ""
        if value == "RUN_STARTED":
            version = (getattr(event, "metadata", None) or {}).get("version")
        elif value == "TEXT_MESSAGE_CONTENT":
            texts.append(str(getattr(event, "delta", "")))
        elif isinstance(event, CustomEvent) and event.name == ANSWER_RECORDED_EVENT:
            answer_id = str((event.value or {}).get("answerId") or "") or None
        elif isinstance(event, RunFinishedEvent):
            result = dict(event.result or {})
            status = str(result.get("status") or "success")
            if isinstance(event.outcome, RunFinishedInterruptOutcome):
                interrupts = [i.model_dump(mode="json", by_alias=True, exclude_none=True) for i in event.outcome.interrupts]
        elif isinstance(event, RunErrorEvent):
            status, error = "error", event.message
            meta = event.metadata or {}
            step_count = int(meta.get("stepCount", 0) or 0)
            version = meta.get("version", version)
            result = {"traceId": meta.get("traceId")}
    return TurnResult(
        text="".join(texts),
        status=status,
        outcome=result.get("outcome") or ("error" if status == "error" else None),
        version=result.get("version", version),
        trace_id=result.get("traceId"),
        answer_id=answer_id or result.get("answerId"),
        step_count=int(result.get("stepCount", step_count)),
        interrupts=interrupts,
        error=error,
    )


__all__ = [
    "OUTCOME_EVENT",
    "Detail",
    "DetailOf",
    "RecordingConfig",
    "TurnInput",
    "TurnRecording",
    "TurnResult",
    "collect_turn",
    "jsonable",
    "resolve_detail",
    "run_turn",
    "step_path",
]
