"""管理端讀對話紀錄：依 agent 列出回答、看單筆。與使用者自己的 `build_record_router` 分開掛。

    app.include_router(
        build_record_admin_router(
            store=lambda r: r.app.state.record_store,
            verify_token=verify,
            agent_ids=["assistant"],
            scope_of=scope_of,                  # 項目決定誰看得到哪些租戶
            trace_links=links_of,               # 選填：trace id → {名稱: 網址}
            trace_retention_days=30,            # 選填：超過就標已過期
            evidence_changed=changed,           # 選填：依據之後改過沒
        ),
        prefix="/admin",
    )

## 誰看得到什麼由項目決定

`scope_of(identity, agent_id)` 回 `RecordScope`：

| 回傳 | 意思 |
|---|---|
| `None` 或 `RecordScope.none()` | 看不到，兩個端點都回 403 |
| `RecordScope.all_tenants()` | 這個 agent 所有租戶的紀錄 |
| `RecordScope.of("t1", "t2")` | 只看這些租戶 |

列出與單筆都套同一個範圍。範圍外的單筆、不屬於這個 agent 的單筆一律 404，不透露存不存在。
預設失敗是收窄：項目忘了限租戶時不會變成看得到全部，要看全部得明確回 `all_tenants()`。

## 查看留紀錄

單筆每被讀一次，就用 `RecordStore.record_answer_access` 寫一筆查看紀錄（誰、什麼角色、哪一筆）。
紀錄寫不進去就不給內容（500）：看了卻沒留紀錄，事後說不出誰看過。

## 追蹤連結

`trace_links(trace_id)` 回 `{名稱: 網址}`。給了 `trace_retention_days`，回答的時間超過保留天數時
連結標 `expired: true`、不給網址（追蹤服務那邊已經清掉，點了也是空的）。沒注入就不給連結。

## 依據之後改過沒

`evidence_changed(agent_id, evidence_item)` 回 `True`（之後改過）、`False`（沒改）或 `None`（不知道），
可以是 async。單筆讀取時對每項有 `version` 的依據呼叫一次，結果放在那一項的 `changedSince`。
沒注入、那項沒有 `version`、回 `None` 或不是 bool、呼叫丟錯、超過時間上限時是 `null`；丟錯與逾時記
warning，不讓整筆失敗。

一筆的幾項並行問，總共最多等 `evidence_changed_timeout` 秒（預設 2）：一項慢不能拖住整筆詳情，畫面
會一直轉圈、也沒有錯誤訊息。同步的 `evidence_changed` 放到執行緒跑，逾時就不等它（執行緒自己跑完）。
列表不呼叫。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from loguru import logger

from dev.chat.record import RoleOf, VerifyToken, role_from_identity
from dev.record import Actor, Answer, Decision, NodeTiming, RecordAdminStore, TurnTiming

AdminStoreGetter = Callable[[Request], RecordAdminStore]


@dataclass(frozen=True)
class RecordScope:
    """看得到哪些租戶。`tenants` 是 `None` 代表全部租戶；空集合代表看不到。"""

    tenants: frozenset[str] | None

    def __post_init__(self) -> None:
        if self.tenants is None:
            return
        if isinstance(self.tenants, str):
            # 字串會被當成一串字元：covers() 變子字串比對、SQL 端拆成單字元
            raise TypeError(f"tenants 要是租戶 id 的集合，不是字串：{self.tenants!r}；單一租戶用 RecordScope.of(...)")
        object.__setattr__(self, "tenants", frozenset(str(t) for t in self.tenants))

    @classmethod
    def all_tenants(cls) -> RecordScope:
        return cls(None)

    @classmethod
    def of(cls, *tenants: str) -> RecordScope:
        return cls(frozenset(t for t in tenants if t))

    @classmethod
    def none(cls) -> RecordScope:
        return cls(frozenset())

    @property
    def denied(self) -> bool:
        return self.tenants is not None and not self.tenants

    def covers(self, tenant_id: str) -> bool:
        return self.tenants is None or tenant_id in self.tenants


ScopeOf = Callable[[Mapping[str, Any], str], "RecordScope | None | Awaitable[RecordScope | None]"]
TraceLinks = Callable[[str], Mapping[str, str]]
EvidenceChanged = Callable[[str, Mapping[str, Any]], "bool | None | Awaitable[bool | None]"]

_LIST_MAX = 200


def build_record_admin_router(
    *,
    store: AdminStoreGetter,
    verify_token: VerifyToken,
    agent_ids: Collection[str],
    scope_of: ScopeOf,
    role_of: RoleOf = role_from_identity,
    trace_links: TraceLinks | None = None,
    trace_retention_days: int | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    evidence_changed: EvidenceChanged | None = None,
    evidence_changed_timeout: float = 2.0,
) -> APIRouter:
    """管理端讀紀錄的兩條路徑。見模組 docstring。

    - `GET /agent/{id}/records`：查詢參數 `entry`（可重複，只列這些入口）、`excludeEntry`
      （可重複，排除這些入口）、`outcome`（可重複）、`since`、`until`（ISO 8601 要帶時區，`since` 含、
      `until` 不含）、`cursor`、`limit`（1–200，預設 50）。回 `{records: [...], nextCursor}`
    - `GET /agent/{id}/records/{answerId}`：完整的一筆，並留一筆查看紀錄
    - `scope_of(identity, agent_id)`：回 `RecordScope`，可以是 async
    - `role_of(identity)`：查看者的角色，寫進查看紀錄；取不到回 403
    - `trace_links(trace_id)`、`trace_retention_days`：選填，見模組 docstring
    - `now()`：判斷連結過期用的時間，測試注入
    - `evidence_changed(agent_id, item)`、`evidence_changed_timeout`：選填，見模組 docstring
    """
    known = frozenset(agent_ids)
    if not known:
        raise ValueError("agent_ids 不得空")
    if trace_retention_days is not None and trace_retention_days < 0:
        raise ValueError("trace_retention_days 不得為負")
    if evidence_changed_timeout <= 0:
        raise ValueError("evidence_changed_timeout 要大於 0")
    router = APIRouter()

    async def viewer(request: Request, agent_id: str) -> tuple[Actor, RecordScope]:
        identity = verify_token(request)
        if agent_id not in known:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {agent_id}")
        user = identity.get("user_id")
        if not user:
            raise HTTPException(status_code=401, detail="identity lacks user")
        role = role_of(identity)
        if not role:
            raise HTTPException(status_code=403, detail="identity lacks role")
        scope = scope_of(identity, agent_id)
        if inspect.isawaitable(scope):
            scope = await scope
        if scope is None or not isinstance(scope, RecordScope) or scope.denied:
            raise HTTPException(status_code=403, detail="not allowed to view records of this agent")
        return Actor(user_id=str(user), role=str(role)), scope

    async def list_records(
        request: Request,
        requested_agent_id: str,
        entry: list[str] | None = Query(default=None),  # noqa: B008 — FastAPI 的查詢參數寫法
        excludeEntry: list[str] | None = Query(default=None),  # noqa: B008, N803 — 查詢參數名是線材格式
        outcome: list[str] | None = Query(default=None),  # noqa: B008
        since: datetime | None = None,
        until: datetime | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        _, scope = await viewer(request, requested_agent_id)
        for value in (since, until):
            if value is not None and value.tzinfo is None:
                raise HTTPException(status_code=422, detail="since/until must include a timezone offset")
        try:
            page = await store(request).answers_of_agent(
                requested_agent_id,
                tenant_ids=scope.tenants,
                entries=entry or None,
                exclude_entries=excludeEntry or None,
                outcomes=outcome or None,
                since=since,
                until=until,
                cursor=cursor,
                limit=max(1, min(limit, _LIST_MAX)),
            )
        except ValueError as e:  # 目前只有游標會丟
            raise HTTPException(status_code=422, detail=f"invalid query: {e}") from e
        return {"records": [_summary_wire(a) for a in page.answers], "nextCursor": page.next_cursor}

    async def get_record(request: Request, requested_agent_id: str, answer_id: str) -> dict[str, Any]:
        actor, scope = await viewer(request, requested_agent_id)
        records = store(request)
        answer = await records.get_answer(answer_id)
        if answer is None or answer.agent != requested_agent_id or not scope.covers(answer.tenant_id):
            raise HTTPException(status_code=404, detail="record not found")
        try:
            await records.record_answer_access(actor, answer.answer_id)
        except Exception as e:
            logger.exception("[record] 查看紀錄寫入失敗，不給內容 | answer={}", answer.answer_id)
            raise HTTPException(status_code=500, detail="could not record access") from e
        detail = _detail_wire(answer)
        if answer.evidence is not None:
            changed = await _changed_since(
                requested_agent_id, answer, evidence_changed, evidence_changed_timeout
            )
            detail["evidence"] = [{**item, "changedSince": c} for item, c in zip(answer.evidence, changed, strict=True)]
        return {**detail, "traceLinks": _links(answer, trace_links, trace_retention_days, now)}

    router.add_api_route("/agent/{requested_agent_id}/records", list_records, methods=["GET"])
    router.add_api_route("/agent/{requested_agent_id}/records/{answer_id}", get_record, methods=["GET"])
    return router


def _links(
    answer: Answer,
    trace_links: TraceLinks | None,
    retention_days: int | None,
    now: Callable[[], datetime],
) -> dict[str, dict[str, Any]] | None:
    if trace_links is None or not answer.trace_id:
        return None
    try:
        links = dict(trace_links(answer.trace_id))
    except Exception:  # noqa: BLE001 — 連結組不出來不影響看紀錄
        logger.exception("[record] 追蹤連結組不出來 | answer={}", answer.answer_id)
        return None
    expired = retention_days is not None and now() - answer.created_at > timedelta(days=retention_days)
    return {
        str(name): {"url": None, "expired": True} if expired else {"url": str(url), "expired": False}
        for name, url in links.items()
    }


async def _changed_since(
    agent_id: str,
    answer: Answer,
    evidence_changed: EvidenceChanged | None,
    timeout: float,
) -> list[bool | None]:
    """每項依據之後改過沒；問不到的是 None。見模組 docstring「依據之後改過沒」。"""
    items = answer.evidence or ()
    out: list[bool | None] = [None] * len(items)
    if evidence_changed is None:
        return out
    asked = {i: item for i, item in enumerate(items) if item.get("version") is not None}
    if not asked:
        return out
    check = evidence_changed

    async def ask(item: Mapping[str, Any]) -> bool | None:
        if inspect.iscoroutinefunction(check):
            result = await check(agent_id, item)
        else:
            # 同步的放執行緒：卡住的同步呼叫會卡住整個事件迴圈，時間上限也就沒用
            result = await asyncio.to_thread(check, agent_id, item)
            if inspect.isawaitable(result):
                result = await result
        return result if isinstance(result, bool) else None

    tasks = {asyncio.ensure_future(ask(item)): i for i, item in asked.items()}
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    for task in pending:
        task.cancel()
    if pending:
        logger.warning(
            "[record] 依據改過沒超過 {} 秒沒回，當不知道 | answer={} items={}",
            timeout,
            answer.answer_id,
            sorted(tasks[t] + 1 for t in pending),
        )
    for task in done:
        i = tasks[task]
        error = task.exception()
        if error is not None:
            logger.opt(exception=error).warning(
                "[record] 依據改過沒問不到，當不知道 | answer={} item={}", answer.answer_id, i + 1
            )
            continue
        out[i] = task.result()
    return out


def _timing_wire(timing: TurnTiming | None) -> dict[str, Any] | None:
    if timing is None:
        return None
    return {"totalMs": timing.total_ms, "nodes": [_node_wire(n) for n in timing.nodes]}


def _node_wire(n: NodeTiming) -> dict[str, Any]:
    out: dict[str, Any] = {
        "node": n.node,
        "durationMs": n.duration_ms,
        "modelCalls": n.model_calls,
        "inputTokens": n.input_tokens,
        "outputTokens": n.output_tokens,
    }
    # 有值才帶（不給 null）：舊紀錄與沒起作用的節點沒有這兩鍵。子圖內節點（`外層/內層`）同一條路
    if n.tool_calls:
        out["toolCalls"] = [c.to_dict() for c in n.tool_calls]
    if n.effect is not None:
        out["effect"] = n.effect
    return out


def _summary_wire(a: Answer) -> dict[str, Any]:
    return {
        "answerId": a.answer_id,
        "createdAt": a.created_at.isoformat(),
        "tenantId": a.tenant_id,
        "userId": a.user_id,
        "role": a.actor_role,
        "entry": a.entry,
        "question": a.question,
        "outcome": a.outcome,
        "totalMs": a.timing.total_ms if a.timing is not None else None,
        "traceId": a.trace_id,
    }


def _detail_wire(a: Answer) -> dict[str, Any]:
    return {
        **_summary_wire(a),
        "threadId": a.client_thread_id,
        "turnKind": a.turn_kind.value,
        "answer": a.answer,
        "toolCalls": list(a.tool_calls),
        "version": {"graph": a.graph_version, "prompt": a.prompt_version},
        # agent 宣告的版本，前端拿它查 `/agent/{id}/manifest?version=`。`version` 鍵已是 graph 與提示詞版本
        "manifestVersion": a.manifest_version,
        "timing": _timing_wire(a.timing),
        # 這一輪停在的中斷卡片；續答那筆的 `decision.interruptId` 對得上同一段對話裡某筆的這一欄
        "interruptIds": list(a.interrupt_ids),
        "decision": _decision_wire(a.decision),
        # agent 交的依據與追問（`submit_record_part`），原樣帶出；沒交或加欄位前的舊列是 null
        "evidence": list(a.evidence) if a.evidence is not None else None,
        "clarify": a.clarify,
        # agent 自訂的明細，原樣帶出；沒交或加欄位前的舊列是 null
        "detail": a.detail,
    }


def _decision_wire(d: Decision | None) -> dict[str, Any] | None:
    if d is None:
        return None
    out: dict[str, Any] = {
        "userId": d.user_id,
        "role": d.role,
        "decidedAt": d.decided_at.isoformat(),
        "interruptId": d.interrupt_id,
        "action": d.action.value,
    }
    if d.edited is not None:
        out["edited"] = d.edited
    if d.reason is not None:
        out["reason"] = d.reason
    return out


__all__ = ["EvidenceChanged", "RecordScope", "ScopeOf", "TraceLinks", "build_record_admin_router"]
