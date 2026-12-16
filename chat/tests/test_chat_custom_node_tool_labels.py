"""自寫節點的工具在標籤檔宣告（`reported_by`）：進 manifest `tools[]`，回報時紀錄的 `tool_calls` 帶 target。

走真的路：標籤檔 → `build_manifest` → copilot router 跑一輪 → 寫進紀錄的 `timing.nodes[].tool_calls`。
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.agui import build_copilot_router
from dev.chat.core import RecordingConfig
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.chat.turn_timing import areport_tool_call
from dev.manifest import build_manifest
from dev.manifest.flowread import flow_structure, node_ids, route_names
from dev.manifest.framework import ROUTE_LABELS
from dev.record import AgentVersion, Answer, NewAnswer, ToolCallTarget

AGENT_ID = "demo"

TOOLS = """
[tools.fetch_remote]
label = "讀假單"
target = "ref"
reported_by = ["direct:fetch"]
"""


async def _fetch(state: ChatState) -> dict[str, Any]:
    await areport_tool_call("fetch_remote", {"ref": "R-0001", "extra": 1})
    await areport_tool_call("other_client", {"ref": "R-0002"})  # 沒宣告：照舊只記名字
    return {"messages": [AIMessage(content="好了")]}


def _agent() -> IntentRouter:
    b = StateGraph(ChatState)
    b.add_node("fetch", _fetch)
    b.add_edge(START, "fetch")
    b.add_edge("fetch", END)
    return IntentRouter(flows={"direct": b.compile()}, default_flow="direct", checkpointer=MemorySaver())


class _Store:
    def __init__(self) -> None:
        self.answers: list[Answer] = []
        self._ids = itertools.count(1)

    async def add_answer(self, new: NewAnswer) -> Answer:
        key = new.key
        answer = Answer(
            answer_id=f"ans-{next(self._ids)}", conversation_key=new.conversation_key,
            client_thread_id=new.client_thread_id, agent=key.agent, tenant_id=key.tenant_id, user_id=key.user_id,
            actor_role=new.actor.role, graph_version=new.version.graph, prompt_version=new.version.prompt,
            trace_id=new.trace_id, turn_kind=new.turn_kind, question=new.question, answer=new.answer,
            tool_calls=new.tool_calls, outcome=new.outcome, created_at=datetime.now(UTC), entry=new.entry,
            timing=new.timing, manifest_version=new.manifest_version,
        )
        self.answers.append(answer)
        return answer


def _label_text(agent: IntentRouter) -> str:
    """圖上每個節點、路由函式各一節（名字照抄 id），加上工具宣告。"""
    structure = flow_structure(agent.get_compiled_graph())
    assert structure is not None
    nodes = [f'[nodes."{i}"]\nlabel = "{i}"' for i in node_ids(structure)]
    routes = [f'[routes."{r}"]\nlabel = "{r}"' for r in route_names(structure) if r not in ROUTE_LABELS]
    return "\n".join([*nodes, *routes, TOOLS])


def _verify(request: Request) -> dict[str, Any]:
    return {"tenant_id": "tenant-a", "user_id": "user-a", "user_token": "fake-token", "role": "member"}


async def test_declared_custom_node_tool_reaches_manifest_and_recorded_target(tmp_path: Path) -> None:
    """會紅：manifest 沒收自寫節點的工具，或回報時沒照宣告取 target；沒宣告的工具丟例外或多帶 target。"""
    path = tmp_path / "node_labels.toml"
    agent = _agent()
    path.write_text(_label_text(agent), encoding="utf-8")
    manifest = build_manifest(agent, labels=path, id=AGENT_ID, name="示範")

    assert [(t.name, t.label, t.target) for t in manifest.tools or ()] == [("fetch_remote", "讀假單", "ref")]
    assert "reported_by" not in manifest.to_json()["tools"][0]  # 只用來對照圖，不進 manifest

    store = _Store()
    app = FastAPI()
    app.include_router(
        build_copilot_router(
            get_agent=lambda r: agent, verify_token=_verify, agent_id=AGENT_ID, manifest=manifest,
            recording=RecordingConfig(
                store=lambda r: store, version=AgentVersion(graph="g", prompt="p"), trace_id_of=lambda r: None
            ),
        ),
        prefix="/agui",
    )
    body = {"threadId": "thread-1", "runId": "run-1", "messages": [{"id": "m1", "role": "user", "content": "查"}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/agui/agent/{AGENT_ID}/run", json=body)
    assert resp.status_code == 200
    assert "RUN_ERROR" not in resp.text

    (answer,) = store.answers
    assert answer.timing is not None
    calls = {n.node: n.tool_calls for n in answer.timing.nodes if n.tool_calls}
    assert calls == {
        "direct/fetch": (ToolCallTarget("fetch_remote", "R-0001"), ToolCallTarget("other_client")),
    }
