"""測試用的範例 agent：一個 IntentRouter，兩個 flow。名稱與內容都是假的。

`Variant` 讓測試造出「改了一個宣告」的版本，而不改這個檔案。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.flow_builders import build_static_reply_subgraph
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.contracts import Checkpoint, Effect, domain_tool, implements
from dev.contracts.guardrail import GuardrailPolicies, Locator, Policy, Rail
from dev.contracts.node_io import node_io, route_labels
from dev.contracts.slot import SlotSpec
from dev.contracts.standard_ref import StandardRef
from dev.contracts.tool_access import grant_tools, requires_tools

SAMPLE_PROMPT = "你是範例助手。只回答範例問題。\n不要編造。"

SAMPLE_SLOTS = (
    SlotSpec("item_name", required=True, resolution="free_text", description="要申請的假品項"),
    SlotSpec("note", required=False, resolution="free_text", description="備註"),
)


class SampleTool(str, Enum):
    LOOKUP = "lookup_item"
    SUBMIT = "submit_item"


class SampleGuard(str, Enum):
    CONFIRM_BEFORE_WRITE = "confirm-before-write"
    TOOL_SCOPE = "tool-scope"


POLICIES = GuardrailPolicies({
    SampleGuard.CONFIRM_BEFORE_WRITE: Policy(Rail.DIALOG, Locator.SITE, StandardRef("EXAMPLE-STD-1")),
    SampleGuard.TOOL_SCOPE: Policy(Rail.TOOL_EXECUTION, Locator.RULE),
})


@domain_tool(effect=Effect.READ)
def lookup_item(name: str) -> dict:
    """依名稱查一筆假品項。"""
    return {"name": name}


@dataclass(frozen=True)
class Variant:
    """測試要的變化。預設值就是 golden file 的那一版。"""

    collect_summary: str = "從這一輪的話抽出品項"
    drop_confirm_decl: bool = False
    submit_idempotent: bool = True


def make_submit_tool(idempotent: bool) -> Any:
    @domain_tool(effect=Effect.WRITE, idempotent=idempotent)
    def submit_item(name: str, note: str = "") -> dict:
        """送出一筆假申請。"""
        return {"ok": True}

    return submit_item


def _make_collect(summary: str) -> Any:
    @requires_tools(SampleTool.LOOKUP)
    def factory(tools: dict) -> Any:
        @implements(Checkpoint.ENTITY_EXTRACTION, Checkpoint.TOOL_CALLING, extracts=("form_slots",))
        @node_io(summary=summary, label="收集", reads=("messages",), writes={"form_slots": "dict"})
        async def collect(state: ChatState) -> dict:
            return {"form_slots": {"item_name": "假品項"}}

        return collect

    return factory


@route_labels({"ready": "欄位齊了", "missing": "還缺欄位"})
def route_after_collect(state: ChatState) -> str:
    return "ready" if state.get("form_slots") else "missing"


async def ask_missing(state: ChatState) -> dict:
    return {"messages": [AIMessage(content="還缺什麼？")]}


async def confirm(state: ChatState) -> dict:
    return {}


def _decorate_confirm(drop: bool) -> Any:
    async def confirm_node(state: ChatState) -> dict:
        return await confirm(state)

    if drop:
        return confirm_node
    decorated = node_io(summary="送出前請使用者確認", label="確認", reads=("form_slots",))(confirm_node)
    decorated = implements(Checkpoint.HUMAN_IN_THE_LOOP, Checkpoint.GUARDRAILS)(decorated)
    return POLICIES.enforces(SampleGuard.CONFIRM_BEFORE_WRITE)(decorated)


@requires_tools(SampleTool.SUBMIT)
def _submit_factory(tools: dict) -> Any:
    @implements(Checkpoint.TOOL_CALLING)
    @node_io(summary="確認後送出申請", label="送出", reads=("form_slots",), writes={"messages": "list"})
    async def submit(state: ChatState) -> dict:
        return {"messages": [AIMessage(content="已送出")]}

    return submit


def build_request_flow(variant: Variant) -> Any:
    available = {SampleTool.LOOKUP: lookup_item,
                 SampleTool.SUBMIT: make_submit_tool(variant.submit_idempotent)}
    ask = node_io(summary="問還缺的欄位", label="追問", writes={"messages": "list"})(ask_missing)
    builder = StateGraph(ChatState)
    builder.add_node("collect", grant_tools(_make_collect(variant.collect_summary), available=available)())
    builder.add_node("ask_missing", ask)
    builder.add_node("confirm", _decorate_confirm(variant.drop_confirm_decl))
    builder.add_node("submit", grant_tools(_submit_factory, available=available)())
    builder.add_edge(START, "collect")
    builder.add_conditional_edges("collect", route_after_collect, {"ready": "confirm", "missing": "ask_missing"})
    builder.add_edge("ask_missing", END)
    builder.add_edge("confirm", "submit")
    builder.add_edge("submit", END)
    return builder.compile()


def build_agent(variant: Variant = Variant()) -> IntentRouter:
    flows = {
        "request": build_request_flow(variant),
        "chat": build_static_reply_subgraph("這是範例回覆", label="閒聊"),
    }
    return IntentRouter(flows=flows, default_flow="chat", checkpointer=InMemorySaver())


def catalog(variant: Variant = Variant()) -> list[Any]:
    return [lookup_item, make_submit_tool(variant.submit_idempotent)]
