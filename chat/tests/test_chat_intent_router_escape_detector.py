"""`IntentRouter(escape_detector=...)`：表單內逃生改由注入的策略判斷。

見 `dev.chat.form_escape` 模組 docstring。沒注入時的行為（信心＋margin 門檻）由
`test_default_path_still_uses_classifier_thresholds` 釘住。
"""
from __future__ import annotations


import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.declare import text_reply_node
from dev.chat.form_escape import EscapeDecision
from dev.chat.intent_classifier import IntentResult
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState


def _flow(name: str):
    @text_reply_node
    async def reply(state: ChatState) -> dict:
        return {"messages": [AIMessage(content=f"{name}-reply")]}

    builder = StateGraph(ChatState)
    builder.add_node(f"{name}_reply", reply)
    builder.add_edge(START, f"{name}_reply")
    builder.add_edge(f"{name}_reply", END)
    return builder.compile()


class _FixedClassifier:
    def __init__(self, name: str, confidence: float = 0.95, scores: dict | None = None):
        self.name, self.confidence, self.scores = name, confidence, scores
        self.calls: list[str] = []

    async def classify(self, text: str) -> IntentResult:
        self.calls.append(text)
        return IntentResult(name=self.name, confidence=self.confidence, scores=self.scores)


class _FixedDetector:
    def __init__(self, decision: EscapeDecision):
        self.decision = decision
        self.calls: list[dict] = []

    async def detect(self, text, *, active_flow, last_prompt):
        self.calls.append({"text": text, "active_flow": active_flow, "last_prompt": last_prompt})
        return self.decision


async def _run_in_form(router: IntentRouter, thread_id: str, message: str):
    graph = router.get_compiled_graph()
    config = {"configurable": {"thread_id": thread_id}}
    await graph.aupdate_state(config, {
        "active_flow": "form",
        "messages": [AIMessage(content="請問你的偏好是什麼？")],
    })
    reply = await router.chat(thread_id=thread_id, message=message)
    state = await graph.aget_state(config)
    return reply, state.values.get("active_flow")


def _router(classifier, detector=None) -> IntentRouter:
    return IntentRouter(
        flows={"form": _flow("form"), "other": _flow("other"), "fallback": _flow("fallback")},
        default_flow="fallback",
        checkpointer=MemorySaver(),
        intent_classifier=classifier,
        escape_detector=detector,
    )


@pytest.mark.asyncio
async def test_detector_says_stay_keeps_form_without_classifying():
    classifier = _FixedClassifier("other")
    detector = _FixedDetector(EscapeDecision(leave=False, source="llm"))
    reply, active = await _run_in_form(_router(classifier, detector), "stay", "偏好安靜一點")
    assert reply == "form-reply"
    assert classifier.calls == [], "注入偵測器後，表單內不該每輪分類"
    assert detector.calls[0]["last_prompt"] == "請問你的偏好是什麼？"
    assert detector.calls[0]["active_flow"] == "form"


@pytest.mark.asyncio
async def test_detector_leave_with_target_routes_there_and_clears_form():
    classifier = _FixedClassifier("form")
    detector = _FixedDetector(EscapeDecision(leave=True, source="phrase", target_intent="other"))
    reply, active = await _run_in_form(_router(classifier, detector), "leave-target", "不想填了")
    assert reply == "other-reply"
    assert active is None
    assert classifier.calls == []


@pytest.mark.asyncio
async def test_detector_leave_without_target_classifies_once():
    classifier = _FixedClassifier("other")
    detector = _FixedDetector(EscapeDecision(leave=True, source="llm"))
    reply, active = await _run_in_form(_router(classifier, detector), "leave-classify", "收費怎麼算")
    assert reply == "other-reply"
    assert active is None
    assert classifier.calls == ["收費怎麼算"]


@pytest.mark.asyncio
async def test_classifier_cannot_overturn_detector_leave():
    """偵測器判離開、分類器判回目前的 flow：送 default_flow，不留在表單。"""
    classifier = _FixedClassifier("form")
    detector = _FixedDetector(EscapeDecision(leave=True, source="llm"))
    reply, active = await _run_in_form(_router(classifier, detector), "leave-overturn", "先不談")
    assert reply == "fallback-reply"
    assert active is None


@pytest.mark.asyncio
async def test_default_path_still_uses_classifier_thresholds():
    """沒注入偵測器＝現行行為：分類到別的 flow、信心與 margin 都過 escape 門檻才離開，
    不過就 sticky。兩個方向都釘住。"""
    high = _FixedClassifier("other", confidence=0.95, scores={"other": 0.95, "form": 0.2})
    reply, active = await _run_in_form(_router(high), "default-escape", "查紀錄")
    assert (reply, active) == ("other-reply", None)

    low_margin = _FixedClassifier("other", confidence=0.95, scores={"other": 0.95, "form": 0.9})
    reply, active = await _run_in_form(_router(low_margin), "default-sticky", "查紀錄")
    assert (reply, active) == ("form-reply", "form")
