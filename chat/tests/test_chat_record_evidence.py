"""一輪結果的依據與追問（`submit_record_part(evidence=, clarify=)`）：合併、交出時驗形狀、管理端單筆帶出。

不要資料庫。真的 Postgres 從一輪對話寫入到管理端單筆讀回在 `tests/test_turn_evidence_end_to_end.py`。

對照單子驗收：
1. 兩個節點各交一部分 `evidence`，寫入後兩部分都在、照交出順序。會紅：後交的蓋掉前交的
2. 交出缺 `label` 的依據項當場丟錯、訊息指出第幾項。會紅：寫入時才失敗或靜默寫入
3. 單筆端點帶出 `evidence`、`clarify`；沒交的是 null
"""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router
from dev.chat.core import RecordingConfig
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.record_admin import RecordScope, _summary_wire, build_record_admin_router
from dev.chat.record_part import RecordPart, collect_record_part, submit_record_part
from dev.chat.state import ChatState
from dev.record import AccessRecord, Actor, AgentVersion, Answer, NewAnswer, Signal, SignalKind, TurnKind
from dev.record.model import SOURCE_OF_KIND

AGENT_ID = "demo"
FIRST = [{"source": "row:1", "label": "第一筆"}, {"source": "row:2", "label": "第二筆", "url": "https://example.test/2"}]
SECOND = [{"source": "repo:fake/demo#a.md@0000000", "label": "說明檔", "excerpt": "一段假的摘錄"}]
ASKED = {"asked": "要查哪一個？", "candidates": ["甲", "乙"]}


class FakeStore:
    """記下核心交來的 `NewAnswer`，也給管理端讀。"""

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
            evidence=new.evidence,
            clarify=new.clarify,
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

    async def get_answer(self, answer_id: str) -> Answer | None:
        return next((a for a in self.answers if a.answer_id == answer_id), None)

    async def record_answer_access(self, viewer: Actor, answer_id: str, *, reason: str | None = None) -> AccessRecord:
        return AccessRecord(
            access_id="acc-1",
            viewer_id=viewer.user_id,
            viewer_role=viewer.role,
            conversation_key="",
            reason=reason,
            created_at=datetime.now(UTC),
            answer_id=answer_id,
        )


def _flow(*, ask: bool = True) -> Any:
    async def search(state: ChatState) -> dict[str, Any]:
        submit_record_part(evidence=FIRST)
        submit_record_part(clarify={"asked": "先問的", "candidates": []})
        return {}

    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        submit_record_part(evidence=SECOND)
        if ask:
            submit_record_part(clarify=ASKED)
        return {"messages": [AIMessage(content="這是回答")]}

    builder = StateGraph(ChatState)
    builder.add_node("search", search)
    builder.add_node("reply", reply)
    builder.add_edge(START, "search")
    builder.add_edge("search", "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _plain_flow() -> Any:
    @text_reply_node
    async def reply(state: ChatState) -> dict[str, Any]:
        return {"messages": [AIMessage(content="這是回答")]}

    builder = StateGraph(ChatState)
    builder.add_node("reply", reply)
    builder.add_edge(START, "reply")
    builder.add_edge("reply", END)
    return builder.compile()


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": request.headers.get("x-user", "user-a"), "role": "member"}


def _app(store: FakeStore, flow: Any) -> FastAPI:
    agent = IntentRouter(flows={"main": flow}, default_flow="main", checkpointer=MemorySaver())
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent,
            verify_token=_verify,
            agent_id=AGENT_ID,
            recording=RecordingConfig(
                store=lambda r: store,
                version=AgentVersion(graph="graph-v1", prompt="prompt-v1"),
                trace_id_of=lambda r: None,
            ),
        ),
        prefix="/agui",
    )
    app.include_router(
        build_record_admin_router(
            store=lambda r: store,  # type: ignore[arg-type,return-value]  # 假 store 只實作用到的方法
            verify_token=_verify,
            agent_ids=[AGENT_ID],
            scope_of=lambda identity, agent_id: RecordScope.all_tenants(),
        ),
        prefix="/admin",
    )
    return app


async def _run_and_read(flow: Any) -> tuple[FakeStore, dict[str, Any]]:
    store = FakeStore()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(store, flow)), base_url="http://test") as client:
        resp = await client.post(
            f"/agui/agent/{AGENT_ID}/run",
            json={"threadId": "thread-1", "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": "問"}]},
        )
        assert resp.status_code == 200, resp.text
        (answer,) = store.answers
        detail = await client.get(f"/admin/agent/{AGENT_ID}/records/{answer.answer_id}", headers={"x-user": "admin-1"})
    assert detail.status_code == 200, detail.text
    return store, detail.json()


async def test_two_nodes_evidence_both_kept_in_sequence_and_detail_returns_them() -> None:
    """驗收 1、3：兩個節點各交一部分，寫入時兩部分都在、照交出順序；`clarify` 後交的蓋前面；單筆原樣帶出。"""
    store, detail = await _run_and_read(_flow())

    (answer,) = store.answers
    assert answer.evidence == (*FIRST, *SECOND)
    assert answer.clarify == ASKED
    # 沒注入 `evidence_changed`：每項多 `changedSince: null`，其餘原樣
    assert detail["evidence"] == [{**e, "changedSince": None} for e in (*FIRST, *SECOND)]
    assert detail["clarify"] == ASKED


async def test_without_submission_both_are_null() -> None:
    """驗收 3：agent 沒交時寫入 None，單筆照實回 null（不是缺鍵）。"""
    store, detail = await _run_and_read(_plain_flow())

    (answer,) = store.answers
    assert (answer.evidence, answer.clarify) == (None, None)
    assert "evidence" in detail and detail["evidence"] is None
    assert "clarify" in detail and detail["clarify"] is None


def test_list_rows_do_not_carry_evidence() -> None:
    """單子規則 5：列表不帶這兩欄。"""
    answer = Answer(
        answer_id="ans-1",
        conversation_key="demo:tenant-a:user-a:0123456789abcdef",
        client_thread_id="thread-1",
        agent="demo",
        tenant_id="tenant-a",
        user_id="user-a",
        actor_role="member",
        graph_version="g",
        prompt_version="p",
        trace_id=None,
        turn_kind=TurnKind.MESSAGE,
        question="問",
        answer="答",
        tool_calls=(),
        outcome="done",
        created_at=datetime.now(UTC),
        evidence=tuple(FIRST),
        clarify=ASKED,
    )
    row = _summary_wire(answer)
    assert "evidence" not in row and "clarify" not in row


def test_merge_appends_evidence_and_later_clarify_wins() -> None:
    """合併規則：`evidence` 接在後面；`clarify` 後交的蓋前面；沒交的欄位不動。"""
    with collect_record_part() as bucket:
        submit_record_part(evidence=FIRST[:1])
        submit_record_part(clarify={"asked": "先問的"})
        submit_record_part(role="fake-role")
        submit_record_part(evidence=FIRST[1:])
        submit_record_part(clarify=ASKED)
        submit_record_part(question="遮蔽後")
    assert bucket.part.evidence == tuple(FIRST)
    assert bucket.part.clarify == ASKED
    assert bucket.part.role == "fake-role"


def test_empty_evidence_is_kept_as_empty_list() -> None:
    """交了空清單與沒交不同：空清單照存。"""
    with collect_record_part() as bucket:
        submit_record_part(evidence=[])
    assert bucket.part.evidence == ()
    assert RecordPart().merged(RecordPart(evidence=())).evidence == ()


def test_clarify_candidates_default_to_empty() -> None:
    with collect_record_part() as bucket:
        submit_record_part(clarify={"asked": "要哪一個？"})
    assert bucket.part.clarify == {"asked": "要哪一個？", "candidates": []}


def test_missing_label_raises_at_submission_naming_the_item() -> None:
    """驗收 2：第 2 項缺 `label`，交出當下就丟錯並指出第 2 項，暫存裡什麼都沒進。"""
    with collect_record_part() as bucket:
        with pytest.raises(ValueError, match="evidence 第 2 項缺 label"):
            submit_record_part(evidence=[{"source": "row:1", "label": "好的"}, {"source": "row:2"}])
    assert bucket.part == RecordPart()


@pytest.mark.parametrize(
    ("kwargs", "error", "match"),
    [
        ({"evidence": [{"label": "沒有來源"}]}, ValueError, "evidence 第 1 項缺 source"),
        ({"evidence": [{"source": "row:1", "label": ""}]}, ValueError, "evidence 第 1 項缺 label"),
        ({"evidence": [{"source": "row:1", "label": "x", "score": 1}]}, ValueError, "第 1 項有認不得的鍵"),
        ({"evidence": [{"source": "row:1", "label": "x", "url": 3}]}, TypeError, "第 1 項的 url"),
        ({"evidence": ["row:1"]}, TypeError, "evidence 第 1 項要是 dict"),
        ({"evidence": {"source": "row:1", "label": "x"}}, TypeError, "dict 的序列"),
        ({"clarify": {"candidates": []}}, ValueError, "clarify 缺 asked"),
        ({"clarify": {"asked": "?", "extra": 1}}, ValueError, "認不得的鍵"),
        ({"clarify": {"asked": "?", "candidates": "甲乙"}}, TypeError, "candidates 要是序列"),
        ({"clarify": {"asked": "?", "candidates": [object()]}}, TypeError, "轉成 JSON"),
        ({"clarify": "要哪一個？"}, TypeError, "clarify 要是 dict"),
        ({"evidence": [{"source": "row:1", "label": "x", "excerpt": "a\x00b"}]}, ValueError, "第 1 項含 NUL"),
        ({"clarify": {"asked": "?", "candidates": [{"name": "a\x00"}]}}, ValueError, "clarify 含 NUL"),
    ],
)
def test_bad_shapes_raise_at_submission(kwargs: dict[str, Any], error: type[Exception], match: str) -> None:
    """沒接紀錄時也要丟：形狀錯是節點寫錯，開發時就要紅。"""
    with pytest.raises(error, match=match):
        submit_record_part(**kwargs)


def test_submitted_evidence_is_copied() -> None:
    """交出後節點再改自己的 list，紀錄不跟著變。"""
    items = [{"source": "row:1", "label": "原本"}]
    candidates = ["甲"]
    with collect_record_part() as bucket:
        submit_record_part(evidence=items, clarify={"asked": "?", "candidates": candidates})
        items[0]["label"] = "改了"
        items.append({"source": "row:2", "label": "後加"})
        candidates.append("乙")
    assert bucket.part.evidence == ({"source": "row:1", "label": "原本"},)
    assert bucket.part.clarify == {"asked": "?", "candidates": ["甲"]}


def test_escaped_text_that_looks_like_nul_is_allowed() -> None:
    """字面上的 `\\u0000`（反斜線開頭的六個字元）不是 NUL，照收。"""
    with collect_record_part() as bucket:
        submit_record_part(evidence=[{"source": "row:1", "label": "\\u0000"}])
    assert bucket.part.evidence == ({"source": "row:1", "label": "\\u0000"},)


def test_optional_none_fields_are_dropped() -> None:
    with collect_record_part() as bucket:
        submit_record_part(evidence=[{"source": "row:1", "label": "x", "url": None}])
    assert bucket.part.evidence == ({"source": "row:1", "label": "x"},)


def test_record_part_defaults_keep_old_construction() -> None:
    """公開型別只增不改：舊的建構方式照常。"""
    assert replace(RecordPart(question="q"), role="r") == RecordPart(question="q", role="r")
