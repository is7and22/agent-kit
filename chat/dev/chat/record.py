"""對話紀錄接到 AG-UI 端點：每一輪結束自動寫回答，收使用者回饋，查自己的過去對話。

紀錄存在哪裡、表長什麼樣在 `dev.record`；這裡只負責「什麼時候寫、寫什麼」。

## 接法

不改 `build_copilot_router` 的參數：把 `get_agent` 包一層，再多掛一條 router。

    store = app.state.record_store        # dev.record.postgres.open_postgres_record_store 開的
    app.include_router(
        build_copilot_router(
            get_agent=record_turns(
                lambda r: r.app.state.agent,
                store=lambda r: r.app.state.record_store,
                version=AgentVersion(graph=GIT_SHA, prompt=PROMPT_SHA),
                verify_token=verify,
                trace_id_of=current_trace_id,
            ),
            verify_token=verify,
            agent_id="assistant",
        ),
        prefix="/agui",
    )
    app.include_router(
        build_record_router(store=lambda r: r.app.state.record_store, verify_token=verify, agent_ids=["assistant"]),
        prefix="/agui",
    )

## 每一輪結束寫一筆

包過的 agent 照原樣把事件往下送，同時收集這一輪的文字與工具呼叫。看到終結事件
（`done`、`interrupt`、`error`）時，先寫回答與這一輪節點送出的系統訊號，再多送一個
`answer_recorded` 事件（AG-UI 的 `CUSTOM`，`value={"answerId": ...}`），最後才送終結事件。
前端拿這個 id 送回饋。來源沒送終結事件就結束時，在結束處補寫一筆，`outcome` 記
`incomplete`。

寫入失敗不中斷對話：記 error log，這一輪照常結束，只是不送 `answer_recorded`。
客戶端中途斷線（串流被取消）的那一輪也寫，`outcome` 記 `cancelled`，內容是斷線前已送出的部分。
例外中斷的那一輪記 `error`，但串流已經斷了，前端收不到 `answerId`，要從 `/answers` 補。

## 入口與耗時摘要

`entry_of(request)` 給了，每筆回答記入口（值由項目定，例 `web`、`mcp`）；沒給就是空。
每一輪另外帶一個 `TurnTimingCollector` 進 graph 的 `callbacks`（接在原本的後面），在行程內
收各節點耗時與模型用量，寫回答時一起寫成耗時摘要（`dev.chat.turn_timing`）。收集出錯時
摘要留空，回答照寫。

## 角色與 trace id 在請求當下取

`verify_token` 每一輪會多呼叫一次（端點驗過一次，這裡為了取角色再驗一次）。驗證若是遠端
查詢，成本加倍；token 剛好在兩次之間過期，這一輪就不寫。

`astream_events` 一被呼叫就取角色與 trace id，不等串流開始：那時還在請求的處理流程裡，
追蹤套件的 context（例如目前的 span）還在。角色取不到（`role_of` 回空、agent 也沒交）這一輪
就不寫，記 error log：沒有角色的紀錄說不出行為者當時有沒有權限。

## agent 交的那一部分

節點用 `dev.chat.record_part.submit_record_part` 交出要存的問題、回答、工具呼叫明細、角色、依據、追問、
這一輪記不記；寫回答時合併，同一欄位以 agent 交的為準。交了 `record=False` 的那一輪一筆都不寫，
也不記 error。見 `dev.chat.record_part`。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dev.chat.agui import namespaced_thread_id
from dev.chat.attachments import current_attachments
from dev.chat.confirm_gate import read_decision
from dev.chat.declare.flywheel_signal import PendingSignal, collect_pending_signals
from dev.chat.record_part import RecordPart, collect_record_part
from dev.chat.turn_timing import TurnTimingCollector
from dev.record import (
    Actor,
    AgentVersion,
    Answer,
    Decision,
    DecisionAction,
    NewAnswer,
    RecordStore,
    SignalKind,
    TurnKind,
    TurnTiming,
)

if TYPE_CHECKING:
    from dev.chat.agui import ChatAgent

ANSWER_RECORDED_EVENT = "answer_recorded"
SYSTEM_ROLE = "system"

_TERMINAL = frozenset({"done", "interrupt", "error"})

StoreGetter = Callable[[Request], RecordStore]
VerifyToken = Callable[[Request], dict[str, Any]]
RoleOf = Callable[[Mapping[str, Any]], str | None]
EntryOf = Callable[[Request], str | None]


def role_from_identity(identity: Mapping[str, Any]) -> str | None:
    """預設的 `role_of`：取已驗身分的 `role`。"""
    role = identity.get("role")
    return str(role) if role else None


def record_turns(
    get_agent: Callable[[Request], ChatAgent],
    *,
    store: StoreGetter,
    version: AgentVersion,
    verify_token: VerifyToken,
    trace_id_of: Callable[[Request], str | None],
    role_of: RoleOf = role_from_identity,
    entry_of: EntryOf | None = None,
) -> Callable[[Request], ChatAgent]:
    """包 `get_agent`：回傳的 agent 每一輪結束自動寫一筆回答。見模組 docstring。

    - `store(request)`：回 `dev.record.RecordStore`
    - `version`：這個 agent 目前的 graph 與提示詞版本
    - `verify_token(request)`：與 `build_copilot_router` 同一支，用來取角色
    - `trace_id_of(request)`：這一輪的 trace id，取不到回 `None`
    - `role_of(identity)`：從已驗身分取角色，預設讀 `identity["role"]`
    - `entry_of(request)`：這一輪從哪個入口來，取不到回 `None`；不給就不記入口
    """

    def wrapped(request: Request) -> ChatAgent:
        return _RecordingAgent(
            get_agent(request),
            _TurnRecorder(
                request=request,
                store=store(request),
                version=version,
                verify_token=verify_token,
                trace_id_of=trace_id_of,
                role_of=role_of,
                entry_of=entry_of,
            ),
        )

    return wrapped


@dataclass(frozen=True)
class DecisionDraft:
    """續答那一輪在請求當下取得到的決定；誰回覆（角色可能由 agent 中途交）在寫入時才補上。"""

    decided_at: datetime
    interrupt_id: str | None
    action: DecisionAction
    edited: Any = None
    reason: str | None = None

    def complete(self, user_id: str, role: str) -> Decision:
        return Decision(
            user_id=user_id,
            role=role,
            decided_at=self.decided_at,
            interrupt_id=self.interrupt_id,
            action=self.action,
            edited=self.edited,
            reason=self.reason,
        )


class TimingSource(Protocol):
    """給得出這一輪耗時摘要的東西：`TurnTimingCollector`，或核心先算好的那一份。"""

    def summary(self) -> TurnTiming | None: ...


@dataclass
class _Turn:
    conversation_key: str
    client_thread_id: str
    tenant_id: str
    user_id: str
    # 已驗身分的角色；取不到時是 None，要等 agent 交（寫入時再檢查）
    role: str | None
    trace_id: str | None
    turn_kind: TurnKind
    question: str
    entry: str | None = None
    timing: TimingSource | None = None
    decision: DecisionDraft | None = None


@dataclass
class _TurnRecorder:
    request: Request
    store: RecordStore
    version: AgentVersion
    verify_token: VerifyToken
    trace_id_of: Callable[[Request], str | None]
    role_of: RoleOf
    entry_of: EntryOf | None = None

    def start(self, kwargs: Mapping[str, Any], turn_kind: TurnKind, question: str) -> _Turn | None:
        """請求當下取齊這一輪的身分欄位；取不到就回 `None`，這一輪不寫。"""
        try:
            role = self.role_of(self.verify_token(self.request))
            trace_id = self.trace_id_of(self.request)
        except Exception:  # noqa: BLE001 — 注入的函式失敗不能中斷對話
            logger.exception("[record] 取角色或 trace id 失敗，這一輪不寫紀錄")
            return None
        entry: str | None = None
        if self.entry_of is not None:
            try:
                raw = self.entry_of(self.request)
                entry = str(raw) if raw else None
            except Exception:  # noqa: BLE001 — 入口取不到只是少一欄，回答照寫
                logger.exception("[record] 取入口失敗，這一輪的入口留空")
        user_id = kwargs.get("user_id")
        tenant_id = kwargs.get("tenant_id")
        conversation_key = kwargs.get("thread_id")
        if not user_id or not tenant_id or not conversation_key:
            log_missing(role, tenant_id, user_id, conversation_key)
            return None
        return _Turn(
            conversation_key=str(conversation_key),
            client_thread_id=str(kwargs.get("binding_ref") or ""),
            tenant_id=str(tenant_id),
            user_id=str(user_id),
            role=str(role) if role else None,
            trace_id=trace_id,
            turn_kind=turn_kind,
            question=question,
            entry=entry,
            timing=_new_collector(),
        )

    async def run(self, source: AsyncIterator[dict[str, Any]], turn: _Turn | None) -> AsyncIterator[dict[str, Any]]:
        if turn is None:
            async for ev in source:
                yield ev
            return

        texts: list[str] = []
        tools: list[dict[str, Any]] = []
        written = False
        with collect_pending_signals() as pending, collect_record_part() as part:
            try:
                async for ev in source:
                    name = ev.get("event")
                    if name in _TERMINAL and not written:
                        written = True
                        answer_id = await self._write(turn, texts, tools, str(name), pending, part.part)
                        if answer_id is not None:
                            yield _recorded_event(answer_id)
                    else:
                        _observe(ev, texts, tools)
                    yield ev
            except Exception:
                if not written:
                    written = True
                    await self._write(turn, texts, tools, "error", pending, part.part)
                raise
            except BaseException:
                # 客戶端斷線或服務關機：串流被取消（CancelledError）或被關掉（GeneratorExit）。
                # 已經送出的那部分也要留紀錄；shield 讓寫入不跟著被取消。沒有事件迴圈可用時放棄
                if not written:
                    written = True
                    try:
                        await asyncio.shield(self._write(turn, texts, tools, "cancelled", pending, part.part))
                    except BaseException:  # noqa: BLE001 — 收尾中，寫不進去也要讓原本的取消繼續往外走
                        logger.warning("[record] 被取消的那一輪沒寫進紀錄 | thread={}", turn.conversation_key)
                raise
            if not written:
                answer_id = await self._write(turn, texts, tools, "incomplete", pending, part.part)
                if answer_id is not None:
                    yield _recorded_event(answer_id)

    async def _write(
        self,
        turn: _Turn,
        texts: list[str],
        tools: list[dict[str, Any]],
        outcome: str,
        pending: list[PendingSignal],
        part: RecordPart,
    ) -> str | None:
        return await write_turn(self.store, self.version, turn, texts, tools, outcome, pending, part=part)


async def write_turn(
    store: RecordStore,
    version: AgentVersion,
    turn: _Turn,
    texts: list[str],
    tools: list[dict[str, Any]],
    outcome: str,
    pending: list[PendingSignal],
    *,
    manifest_version: str | None = None,
    part: RecordPart | None = None,
    interrupt_ids: Sequence[str] = (),
) -> str | None:
    """寫一輪回答與這一輪節點送出的系統訊號，回 `answer_id`；寫不進去或不寫回 `None`（不丟例外）。

    `part` 是 agent 交的那一部分（`dev.chat.record_part`），同一欄位以它為準；交了 `record=False`
    就不寫、不記 error。`interrupt_ids` 是這一輪停在的中斷卡片；`turn.decision` 有值（續答）時，
    以合併後的使用者與角色補成人的決定一起寫。`record_turns` 與執行核心（`dev.chat.core`）共用這一份。
    """
    part = part or RecordPart()
    if part.skipped:
        pending.clear()
        logger.debug("[record] agent 交了 record=False，這一輪不寫紀錄 | thread={}", turn.conversation_key)
        return None
    role = part.role or turn.role
    if not role:
        log_missing(role, turn.tenant_id, turn.user_id, turn.conversation_key)
        pending.clear()
        return None
    try:
        answer = await store.add_answer(
            NewAnswer(
                conversation_key=turn.conversation_key,
                client_thread_id=turn.client_thread_id,
                tenant_id=turn.tenant_id,
                actor=Actor(user_id=turn.user_id, role=role),
                version=version,
                trace_id=turn.trace_id,
                turn_kind=turn.turn_kind,
                question=turn.question if part.question is None else part.question,
                answer="".join(texts) if part.answer is None else part.answer,
                tool_calls=tuple(tools) if part.tool_calls is None else part.tool_calls,
                outcome=outcome,
                entry=turn.entry,
                timing=_timing_summary(turn),
                manifest_version=manifest_version,
                interrupt_ids=tuple(interrupt_ids),
                decision=turn.decision.complete(turn.user_id, role) if turn.decision is not None else None,
                evidence=part.evidence,
                clarify=part.clarify,
                detail=part.detail,
            )
        )
    except Exception:  # noqa: BLE001 — 紀錄寫不進去不能讓使用者這一輪失敗
        logger.exception("[record] 回答寫入失敗 | thread={}", turn.conversation_key)
        return None
    for signal in list(pending):
        try:
            await store.add_signal(
                answer.answer_id,
                SignalKind.SYSTEM,
                Actor(user_id=f"node:{signal.node}", role=SYSTEM_ROLE),
                subtype=signal.subtype,
                note=signal.note,
            )
        except Exception:  # noqa: BLE001
            logger.exception("[record] 系統訊號寫入失敗 | answer={} | subtype={}", answer.answer_id, signal.subtype)
    pending.clear()
    return answer.answer_id


def decision_draft(decision: object, answered: Collection[str], decided_at: datetime) -> DecisionDraft:
    """續答送來的值 → 人的決定。動作照 `read_decision`：dict 且 `confirmed` 為真值才是確認，其餘一律取消。

    修改後的內容與理由讀 `edited`、`reason` 兩個鍵，有才帶；`reason` 不是字串時轉成 JSON 字串。`answered` 是客戶端回應的中斷 id
    （一次只會有一張卡片）。
    """
    edited: Any = None
    reason: str | None = None
    if isinstance(decision, Mapping):
        edited = decision.get("edited")
        raw_reason = decision.get("reason")
        if isinstance(raw_reason, str):
            reason = raw_reason or None
        elif raw_reason is not None:
            reason = json.dumps(raw_reason, ensure_ascii=False, default=str)
    return DecisionDraft(
        decided_at=decided_at,
        interrupt_id=min(answered) if answered else None,
        action=DecisionAction.CONFIRM if read_decision(decision) else DecisionAction.CANCEL,
        edited=edited,
        reason=reason,
    )


def log_missing(role: object, tenant_id: object, user_id: object, conversation_key: object) -> None:
    """缺角色、租戶、使用者或對話鍵，這一輪不寫：記 error log（不帶問題與回答）。"""
    logger.error(
        "[record] 缺角色、租戶、使用者或對話鍵，這一輪不寫紀錄 | role={} | tenant={} | user={} | thread={}",
        role,
        tenant_id,
        user_id,
        conversation_key,
    )


class _RecordingAgent:
    """把事件原樣往下送、順便記錄的 agent。其他屬性（`pending_interrupts` 等）轉給原 agent。"""

    def __init__(self, inner: ChatAgent, recorder: _TurnRecorder) -> None:
        self._inner = inner
        self._recorder = recorder

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def astream_events(self, message: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        if message or (message is not None and current_attachments()):
            kind = TurnKind.MESSAGE
        elif kwargs.get("tool_results"):
            kind = TurnKind.TOOL_RESULTS
        else:
            kind = TurnKind.AGENT_INITIATED
        turn = self._recorder.start(kwargs, kind, message or "")
        return self._recorder.run(self._inner.astream_events(message=message, **_with_timing(kwargs, turn)), turn)

    def aresume_events(self, decision: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        question = json.dumps(decision, ensure_ascii=False, default=str)
        turn = self._recorder.start(kwargs, TurnKind.RESUME, question)
        return self._recorder.run(self._inner.aresume_events(decision=decision, **_with_timing(kwargs, turn)), turn)


def _new_collector() -> TurnTimingCollector | None:
    try:
        return TurnTimingCollector()
    except Exception:  # noqa: BLE001 — 收集器建不起來只是沒有摘要
        logger.exception("[record] 耗時摘要收集器建立失敗，這一輪的摘要留空")
        return None


def _with_timing(kwargs: dict[str, Any], turn: _Turn | None) -> dict[str, Any]:
    """把這一輪的收集器接在原本的 callbacks 後面；原本的 list 不動（router 每輪共用同一份）。"""
    if turn is None or turn.timing is None:
        return kwargs
    return {**kwargs, "callbacks": [*(kwargs.get("callbacks") or ()), turn.timing]}


def _timing_summary(turn: _Turn) -> TurnTiming | None:
    if turn.timing is None:
        return None
    try:
        return turn.timing.summary()
    except Exception:  # noqa: BLE001 — 摘要算不出來，回答照寫
        logger.exception("[record] 耗時摘要計算失敗，這一輪的摘要留空 | thread={}", turn.conversation_key)
        return None


def _recorded_event(answer_id: str) -> dict[str, Any]:
    return {"event": ANSWER_RECORDED_EVENT, "data": json.dumps({"answerId": answer_id})}


def _observe(ev: Mapping[str, Any], texts: list[str], tools: list[dict[str, Any]]) -> None:
    """收這一輪的文字與工具呼叫摘要（名稱與狀態，不收參數與結果）。"""
    name = ev.get("event")
    if name not in ("text", "tool", "client_tool_call"):
        return
    try:
        data = json.loads(ev.get("data") or "{}")
    except (TypeError, ValueError):
        return
    if not isinstance(data, dict):
        return
    if name == "text":
        chunk = data.get("chunk")
        if chunk:
            texts.append(str(chunk))
    elif name == "tool":
        tool, status = str(data.get("name") or ""), str(data.get("status") or "")
        for entry in reversed(tools):
            if entry["name"] == tool and entry.get("status") == "running" and status == "done":
                entry["status"] = "done"
                return
        tools.append({"name": tool, "status": status})
    else:
        tools.append({"name": str(data.get("name") or ""), "status": "client"})


# ── 回饋與查詢端點 ──────────────────────────────────────────────────


class FeedbackBody(BaseModel):
    """`POST /agent/{id}/feedback` 的 body。系統訊號不走這裡，由節點送。"""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    answer_id: str = Field(alias="answerId", min_length=1)
    kind: Literal["thumbs_down", "regenerate"]
    note: str | None = Field(default=None, max_length=500)


def build_record_router(
    *,
    store: StoreGetter,
    verify_token: VerifyToken,
    agent_ids: Collection[str],
    role_of: RoleOf = role_from_identity,
    rate_limit: Callable[[Any], Any] | None = None,  # slowapi 的 limit 裝飾器沒有標型別
) -> APIRouter:
    """使用者自己的回饋與對話查詢。只碰呼叫者自己的資料。

    - `POST /agent/{id}/feedback`：`{answerId, kind: "thumbs_down"|"regenerate", note?}`，
      回 `{signalId}`。回答不是呼叫者的、或不屬於這個 agent，一律 404（不透露存不存在）
    - `GET /agent/{id}/conversations`：呼叫者在這個 agent 的對話列表，給「過去的對話」
    - `GET /agent/{id}/answers?threadId=`：呼叫者某段對話的回答（含 `answerId`），給接回
      對話時替舊回答掛回饋按鈕。訊息原文仍由 `/history` 從 checkpointer 讀

    看別人的對話、待確認佇列、轉評估案例是管理端的事，誰能做由項目決定，不在這裡開；
    項目直接用 `RecordStore`，看別人的對話時呼叫 `record_access` 留紀錄。
    """
    known = frozenset(agent_ids)
    if not known:
        raise ValueError("agent_ids 不得空")
    router = APIRouter()

    def caller(request: Request, agent_id: str) -> tuple[str, str, Actor]:
        identity = verify_token(request)
        if agent_id not in known:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent_id}")
        tenant, user = identity.get("tenant_id"), identity.get("user_id")
        if not tenant or not user:
            raise HTTPException(status_code=401, detail="identity lacks tenant or user")
        role = role_of(identity)
        if not role:
            raise HTTPException(status_code=403, detail="identity lacks role")
        return str(tenant), str(user), Actor(user_id=str(user), role=role)

    async def feedback(request: Request, requested_agent_id: str) -> dict[str, Any]:
        tenant, user, actor = caller(request, requested_agent_id)
        # body 自己解析、不寫成參數標註：rate_limit 包過的 wrapper 讓 FastAPI 解析不到字串標註
        try:
            body = FeedbackBody.model_validate(await request.json())
        except (ValueError, ValidationError) as e:
            raise HTTPException(status_code=422, detail="invalid feedback body") from e
        records = store(request)
        answer = await records.get_answer(body.answer_id)
        if answer is None or (answer.agent, answer.tenant_id, answer.user_id) != (requested_agent_id, tenant, user):
            raise HTTPException(status_code=404, detail="answer not found")
        signal = await records.add_signal(answer.answer_id, SignalKind(body.kind), actor, note=body.note)
        return {"signalId": signal.signal_id}

    async def conversations(request: Request, requested_agent_id: str, limit: int = 50) -> dict[str, Any]:
        tenant, user, _ = caller(request, requested_agent_id)
        rows = await store(request).conversations(
            user, agent=requested_agent_id, tenant_id=tenant, limit=max(1, min(limit, 200))
        )
        return {
            "conversations": [
                {
                    "threadId": c.client_thread_id,
                    "firstQuestion": c.first_question,
                    "answerCount": c.answer_count,
                    "startedAt": c.started_at.isoformat(),
                    "lastAt": c.last_at.isoformat(),
                }
                for c in rows
            ]
        }

    async def answers(request: Request, requested_agent_id: str, threadId: str = "") -> dict[str, Any]:  # noqa: N803 — 查詢參數名是線材格式
        tenant, user, _ = caller(request, requested_agent_id)
        if not threadId:
            raise HTTPException(status_code=422, detail="threadId is required")
        key = namespaced_thread_id(requested_agent_id, tenant, user, threadId)
        rows = await store(request).answers_of(key)
        return {"threadId": threadId, "answers": [_answer_wire(a) for a in rows]}

    feedback_endpoint: Callable[..., Any] = rate_limit(feedback) if rate_limit is not None else feedback
    router.add_api_route(
        "/agent/{requested_agent_id}/feedback", feedback_endpoint, methods=["POST"], response_model=None
    )
    router.add_api_route("/agent/{requested_agent_id}/conversations", conversations, methods=["GET"])
    router.add_api_route("/agent/{requested_agent_id}/answers", answers, methods=["GET"])
    return router


def _answer_wire(a: Answer) -> dict[str, Any]:
    return {
        "answerId": a.answer_id,
        "question": a.question,
        "answer": a.answer,
        "outcome": a.outcome,
        "createdAt": a.created_at.isoformat(),
    }
