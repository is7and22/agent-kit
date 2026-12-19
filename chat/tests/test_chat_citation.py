"""引用查核（`dev.chat.citation`）：依據要在這次執行取到的來源裡找得到，處置決定回答交不交出。

端到端的幾支經 `IntentRouter` 與執行核心跑，看使用者收到的文字與寫進紀錄的內容。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.citation import (
    Citation,
    CitationAction,
    CitationGate,
    CitationPolicy,
    CitationReport,
    CitationResult,
    CitedAnswer,
    ExactCitationChecker,
    Source,
)
from dev.chat.core import TurnInput, TurnRecording, TurnResult, collect_turn, run_turn
from dev.chat.declare import text_reply_node
from dev.chat.intent_router import IntentRouter
from dev.chat.open_exit import build_react_open_exit
from dev.chat.record_part import collect_record_part, submit_record_part
from dev.chat.state import ChatState
from dev.record import AgentVersion, NewAnswer

# 這次執行只讀到兩份；row:9 在資料庫裡有，但這次沒讀
READ = (Source("row:1", "假品項甲的數量是 15 件。"), Source("row:2", "假品項乙已停用。"))
GOOD = Citation("row:1", "甲", excerpt="數量是15件")
ALTERED = Citation("row:2", "乙", excerpt="假品項乙仍在使用")
UNREAD = Citation("row:9", "壬", excerpt="假品項壬的數量是 3 件")
THREAD = "demo:tenant-a:user-a:0123456789abcdef"
DRAFT = "草稿：甲有 15 件"
REFUSAL = "這題先不回答"


async def _found(excerpt: str | None, text: str) -> bool:
    (result,) = await ExactCitationChecker().check([Citation("s", excerpt=excerpt)], [Source("s", text)])
    return result.found


async def test_altered_content_and_unread_source_are_not_found() -> None:
    """驗收 1。會紅：只比編號，或來源範圍放大到沒讀過的。"""
    results = await ExactCitationChecker().check([GOOD, ALTERED, UNREAD], READ)
    assert [r.found for r in results] == [True, False, False]
    assert [r.reason for r in results] == [None, "來源裡沒有這段內容", "這次執行沒有取到這個來源"]


async def test_content_must_come_from_the_cited_source() -> None:
    """內容在別份來源裡有，編號寫錯，也是找不到。"""
    (result,) = await ExactCitationChecker().check([Citation("row:2", excerpt="數量是 15 件")], READ)
    assert not result.found


async def test_any_part_of_the_same_source_counts() -> None:
    parts = [Source("doc", "第一段"), Source("doc", "第二段的內容")]
    (result,) = await ExactCitationChecker().check([Citation("doc", excerpt="第二段")], parts)
    assert result.found


@pytest.mark.parametrize(
    ("excerpt", "text"),
    [
        ("數量：15件", "數量： １５ 件"),
        ("第一行第二行", "第一行\n  第二行"),
        ("version 1.0", "the version\n1.0 (final)"),
        ("共15件", "共 15 件"),
        ("版本是 1.2", "版本是 1.2，3 月發布"),
        ("數量是 15", "數量是 15，20 日到貨"),
        ("20 日到貨", "數量是 15，20 日到貨"),
        ("數量是 15,20 日", "數量是 15，20 日到貨"),
        ("共 15, 20", "共 15, 20, 30 件"),
        ("The cost is 15", "The cost is 15. 2 items left"),
        ("１，２３４ 元", "共 1,234 元"),
    ],
)
async def test_whitespace_and_width_do_not_matter(excerpt: str, text: str) -> None:
    assert await _found(excerpt, text)


@pytest.mark.parametrize(
    ("excerpt", "text"),
    [
        ("5件", "共 15 件"),
        ("共 1", "共 15 件"),
        ("234 元", "共 1,234 元"),
        ("共 1", "共 1.5 倍"),
        ("共 1，", "共 1,234 元"),
        ("２３４ 元", "共 １，２３４ 元"),
        ("15", "1520"),
        ("12", "1 2"),
        ("102", "10²"),
        ("可以退貨", "不可退貨"),
        (None, "任何內容"),
        (" \n", "任何內容"),
    ],
)
async def test_different_content_is_not_found(excerpt: str | None, text: str) -> None:
    assert not await _found(excerpt, text)


# ── 節點 ─────────────────────────────────────────────────────────────


class Gate(CitationGate):
    """從固定的清單給依據；state 只用來數重寫過幾次。"""

    def __init__(self, citations: Sequence[Citation], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.citations = citations
        self.reports: list[CitationReport] = []

    async def cited(self, state: Any) -> CitedAnswer:
        return CitedAnswer(citations=self.citations, sources=READ)

    async def deliver(self, state: Any, report: CitationReport) -> dict[str, Any]:
        self.reports.append(report)
        mark = f"（{len(report.missing)} 條依據查不到）" if report.missing else ""
        return {"messages": [AIMessage(content=DRAFT + mark)]}

    async def withhold(self, state: Any, report: CitationReport) -> dict[str, Any]:
        self.reports.append(report)
        return {"messages": [AIMessage(content=REFUSAL)]}

    @text_reply_node
    async def __call__(self, state: Any) -> Any:
        return await super().__call__(state)


class FakeStore:
    def __init__(self) -> None:
        self.answers: list[NewAnswer] = []

    async def add_answer(self, new: NewAnswer) -> Any:
        self.answers.append(new)
        return type("Saved", (), {"answer_id": "ans-1"})()


def _flow(gate: CitationGate) -> Any:
    builder = StateGraph(ChatState)
    builder.add_node("check", gate)
    builder.add_edge(START, "check")
    builder.add_edge("check", END)
    return builder.compile()


async def _run(flow: Any, checkpointer: MemorySaver | None = None) -> tuple[TurnResult, NewAnswer]:
    store = FakeStore()
    agent = IntentRouter(flows={"main": flow}, default_flow="main", checkpointer=checkpointer or MemorySaver())
    turn = TurnInput(
        agent=agent,
        thread_id=THREAD,
        run_id="run-1",
        common={"thread_id": THREAD, "tenant_id": "tenant-a", "user_id": "user-a"},
        message="問",
        recording=TurnRecording(
            store=store,  # type: ignore[arg-type]  # 假 store 只實作用到的方法
            version=AgentVersion(graph="g", prompt="p"),
            role="member",
            trace_id=None,
            entry=None,
        ),
    )
    result = await collect_turn(run_turn(turn))
    (answer,) = store.answers
    return result, answer


def _checks(answer: NewAnswer) -> list[Any]:
    return [e["check"] for e in answer.evidence or ()]


async def test_block_does_not_deliver_the_answer() -> None:
    """驗收 2（擋下）：使用者收到的與紀錄的回答都沒有草稿。"""
    result, answer = await _run(_flow(Gate([GOOD, ALTERED], on_missing=CitationAction.BLOCK)))
    assert result.text == REFUSAL and answer.answer == REFUSAL
    assert _checks(answer) == [
        {"found": True},
        {"found": False, "reason": "來源裡沒有這段內容", "action": "block"},
    ]


async def test_mark_delivers_and_record_carries_the_mark() -> None:
    """驗收 2（標記）：回答照交，紀錄標得出哪一條找不到。"""
    result, answer = await _run(_flow(Gate([GOOD, UNREAD], on_missing=CitationAction.MARK)))
    assert result.text == f"{DRAFT}（1 條依據查不到）"
    assert _checks(answer) == [
        {"found": True},
        {"found": False, "reason": "這次執行沒有取到這個來源", "action": "mark"},
    ]


async def test_all_found_is_delivered_without_action() -> None:
    result, answer = await _run(_flow(Gate([GOOD], on_missing=CitationAction.BLOCK)))
    assert result.text == DRAFT
    assert _checks(answer) == [{"found": True}]


async def test_failing_checker_never_delivers() -> None:
    class Broken:
        async def check(self, citations: Any, sources: Any) -> Any:
            raise ConnectionError("假的查核服務連不上")

    result, _ = await _run(_flow(Gate([GOOD], on_missing=CitationAction.MARK, checker=Broken())))
    assert result.status == "error" and DRAFT not in result.text


async def test_checker_that_skips_a_citation_is_rejected() -> None:
    class Skips:
        async def check(self, citations: Sequence[Citation], sources: Any) -> list[CitationResult]:
            return [CitationResult(citations[0], True)]

    with pytest.raises(ValueError, match="對不上"):
        await Gate([GOOD, ALTERED], on_missing=CitationAction.BLOCK, checker=Skips())({})


async def test_rewrite_then_block_records_only_the_last_version() -> None:
    """重寫過一次還是不過就擋下。重寫的那一版不進紀錄。"""
    gate: Gate

    def once(state: Any, results: Any) -> CitationAction:
        return CitationAction.BLOCK if gate.reports else CitationAction.REWRITE

    gate = Gate([ALTERED], on_missing=once)
    with collect_record_part() as bucket:
        await gate({})
        assert bucket.part.evidence is None
        await gate({})
    assert [r.action for r in gate.reports] == [CitationAction.REWRITE, CitationAction.BLOCK]
    assert [e["check"]["action"] for e in bucket.part.evidence or ()] == ["block"]


@pytest.mark.parametrize(
    ("on_uncited", "text"), [(None, DRAFT), (CitationAction.BLOCK, REFUSAL)], ids=["預設照交", "設了就擋"]
)
async def test_answer_without_citations(on_uncited: CitationPolicy | None, text: str) -> None:
    result, answer = await _run(_flow(Gate([], on_missing=CitationAction.BLOCK, on_uncited=on_uncited)))
    assert result.text == text
    assert answer.evidence == ()


async def test_unknown_action_is_an_error_not_a_delivery() -> None:
    gate = Gate([ALTERED], on_missing=lambda state, results: "blcok")  # type: ignore[arg-type,return-value]
    with pytest.raises(ValueError, match="blcok"):
        await gate({})
    assert gate.reports == []


@pytest.mark.parametrize("bad", [{"on_missing": None}, {"on_missing": "mark"}, {"on_uncited": "mark"}])
def test_misconfigured_action_fails_at_construction(bad: dict[str, Any]) -> None:
    """會紅：設定漏了變成 None，找不到的依據照樣交出。"""
    with pytest.raises(TypeError, match="要是 CitationAction"):
        Gate([ALTERED], **{"on_missing": CitationAction.BLOCK, **bad})


async def test_blank_citation_from_the_model_is_recorded_as_not_found() -> None:
    """模型寫的依據可能是空的或含 NUL：記成找不到，不能讓整輪失敗。"""
    with collect_record_part() as bucket:
        await Gate([Citation("", excerpt="a\x00b\ud800", url="https://example.test/\x00")], on_missing=CitationAction.BLOCK)({})
    (item,) = bucket.part.evidence or ()
    assert (item["source"], item["excerpt"], item["check"]["found"]) == ("（沒有寫來源）", "ab", False)


async def test_gate_works_as_open_exit_after_step() -> None:
    """接在開放出口：回答已經在 messages 裡，用同一個 id 取代，歷史裡不留原文。"""

    class ExitGate(CitationGate):
        async def cited(self, state: ChatState) -> CitedAnswer:
            return CitedAnswer(citations=[ALTERED], sources=READ)

        async def deliver(self, state: ChatState, report: CitationReport) -> dict[str, Any]:
            return {}

        async def withhold(self, state: ChatState, report: CitationReport) -> dict[str, Any]:
            return {"messages": [AIMessage(content=REFUSAL, id=state["messages"][-1].id)]}

    flow = build_react_open_exit(
        llm=GenericFakeChatModel(messages=iter([AIMessage(content=DRAFT)])),
        tools=[],
        system_prompt="假的提示詞",
        after=[("check", ExitGate(on_missing=CitationAction.BLOCK))],
    )
    store = MemorySaver()
    result, _ = await _run(flow, store)
    assert result.text == REFUSAL
    saved = store.get({"configurable": {"thread_id": THREAD}})
    assert saved is not None and [m.content for m in saved["channel_values"]["messages"]] == ["問", REFUSAL]


@pytest.mark.parametrize(
    ("check", "error"),
    [
        ({"found": "yes"}, TypeError),
        ({"found": False}, ValueError),
        ({"found": True, "score": 1}, ValueError),
        ("ok", TypeError),
    ],
)
def test_bad_check_shape_raises_at_submission(check: Any, error: type[Exception]) -> None:
    with pytest.raises(error, match="第 1 項的 check"):
        submit_record_part(evidence=[{"source": "row:1", "label": "x", "check": check}])
