"""檢查點「有沒有做」：從結構推，拿掉宣告判定不變；有接上不等於做對。"""
from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.memory import InMemoryStore
from langgraph.types import interrupt

from dev.chat.citation import CitationAction, CitationGate, CitationReport, CitedAnswer
from dev.chat.declare.text_reply import collect_text_reply_nodes, text_reply_node
from dev.chat.flow_builders import build_static_reply_subgraph
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.contracts import Checkpoint, implements
from dev.contracts.capability import Capability, grant, requires_capability
from dev.contracts.node_base import EntityExtractor, NodeBase
from dev.contracts.node_io import node_io
from dev.contracts.tool_access import grant_tools, requires_tools
from dev.graphdoc import GraphDocProject, RuleNode, StructureRule, cli
from dev.graphdoc.check import generate, undeclared_errors
from dev.graphdoc.structure import rule_errors
from dev.infra.llm_factory import LlmRoles
from dev.infra.llm_fake import FakeToolCallingModel
from dev.infra.llm_guard import FakeMasker, ModelGuard
from dev.infra.llm_spec import LlmProvider, LlmSpec
from graphdoc_sample.agent import SampleTool, lookup_item


def _project(tmp_path: Path, build: Callable[[], Any], config: str = "",
             rules: tuple[StructureRule, ...] = ()) -> GraphDocProject:
    path = tmp_path / "graphdoc.toml"
    path.write_text('title = "範例"\n' + config, encoding="utf-8")
    return GraphDocProject("shape", path, build, tools=lambda: [lookup_item], structure_rules=rules)


def _graph(nodes: dict[str, Any], **compile_args: Any) -> Any:
    builder = StateGraph(ChatState)
    for name, fn in nodes.items():
        builder.add_node(name, fn)
        builder.add_edge(START, name)
        builder.add_edge(name, END)
    return builder.compile(**compile_args)


def _structure(facts: dict[str, Any], checkpoint: Checkpoint) -> dict[str, Any]:
    return next(i for i in facts["checkpoints"]["items"] if i["checkpoint"] == checkpoint.value)["structure"]


def _row(md: str, name: str) -> str:
    section = md.split("## 檢查點\n", 1)[1]
    return next(line for line in section.splitlines() if line.startswith(f"| {name}"))


class Redacts(NodeBase):
    """範例項目自己的介面。"""


class HollowRedact(Redacts):
    @node_io(summary="遮蔽", label="遮蔽", reads=("messages",))
    async def __call__(self, state: ChatState) -> dict:
        return {}


@node_io(summary="不讀對話", label="其他", reads=("intent",))
async def plain(state: ChatState) -> dict:
    return {}


async def undeclared(state: ChatState) -> dict:
    return {"intent": str(state["messages"])}


def _reads_messages(node: RuleNode) -> bool:
    return "messages" in node.reads


RULE = StructureRule(Checkpoint.GUARDRAILS, Redacts, "讀對話的節點", _reads_messages)


def _plain_reader() -> Any:
    @node_io(summary="沒遮蔽", label="沒遮蔽", reads=("messages",))
    async def reader(state: ChatState) -> dict:
        return {}

    return reader


def test_hollow_node_is_wired_but_not_shown_as_proven(tmp_path: Path) -> None:
    md, _, facts = generate(_project(tmp_path, lambda: _graph({"a": HollowRedact()}), rules=(RULE,)))
    assert _structure(facts, Checkpoint.GUARDRAILS)["state"] == "wired"
    assert "✅ 有接上 | ⚠️ 看印證檔" in _row(md, "8 護欄")
    assert rule_errors(facts) == []
    assert facts["nodes"][0]["reads"] == ["messages"]   # 貼在 __call__ 上的宣告讀得到


def test_one_node_without_the_interface_is_red(tmp_path: Path) -> None:
    """新增的節點不用登記名字就被規則涵蓋。"""
    _, _, facts = generate(_project(
        tmp_path, lambda: _graph({"a": HollowRedact(), "new": _plain_reader(), "other": plain}), rules=(RULE,)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert found["state"] == "missing" and found["nodes"] == ["new"]
    cells = {n["id"]: n["cells"]["guardrails"]["structure"]["state"] for n in facts["nodes"]}
    assert cells == {"a": "wired", "new": "missing", "other": "none"}
    assert len(rule_errors(facts)) == 1 and "new 沒有實作" in rule_errors(facts)[0]


def test_rule_reaches_nodes_in_nested_subgraphs(tmp_path: Path) -> None:
    """文件只展開一層子圖，規則要看到每一層。"""
    mid = _graph({"inner": _graph({"bad": _plain_reader()})})
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"a": HollowRedact(), "mid": mid}), rules=(RULE,)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert (found["state"], found["nodes"]) == ("missing", ["mid:inner:bad"])


def test_undeclared_node_cannot_slip_past_the_rule(tmp_path: Path) -> None:
    """條件靠宣告判斷適不適用；沒宣告就看不出來，不能當成不適用。"""
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"a": HollowRedact(), "new": undeclared}), rules=(RULE,)))
    assert _structure(facts, Checkpoint.GUARDRAILS)["nodes"] == ["new"]
    assert "看不出適不適用" in rule_errors(facts)[0]


def test_rule_that_selects_nothing_is_red(tmp_path: Path) -> None:
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"other": plain}), rules=(RULE,)))
    assert _structure(facts, Checkpoint.GUARDRAILS)["state"] == "missing"


def test_broken_rule_fails_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import graphdoc_sample.project as sample_project

    broken = _project(tmp_path, lambda: _graph({"new": _plain_reader()}), rules=(RULE,))
    monkeypatch.setattr(sample_project, "PROJECT", broken)
    args = ["--project", "graphdoc_sample.project:PROJECT", "--out", str(tmp_path)]
    assert cli.run(args) == 0
    assert cli.run([*args, "--check"]) == 1


def test_rule_condition_cannot_see_node_names() -> None:
    assert not {"id", "name", "label"} & {f.name for f in dataclasses.fields(RuleNode)}


def test_rule_rejects_protocol_without_runtime_check() -> None:
    class Plain(Protocol):
        async def __call__(self, state: Any) -> Any: ...

    with pytest.raises(TypeError):
        StructureRule(Checkpoint.GUARDRAILS, Plain, "全部", lambda n: True)


def test_rule_rejects_interface_every_function_satisfies() -> None:
    @runtime_checkable
    class JustCall(Protocol):
        async def __call__(self, state: Any) -> Any: ...

    with pytest.raises(ValueError, match="普通函式"):
        StructureRule(Checkpoint.GUARDRAILS, JustCall, "全部", lambda n: True)


# ── 拿掉宣告，判定不變 ────────────────────────────────────────────────


@requires_tools(SampleTool.LOOKUP)
def _tool_node(tools: dict) -> Any:
    async def call(state: ChatState) -> dict:
        return {}

    return call


async def _ask(state: ChatState) -> dict:
    interrupt({"text": "可以嗎？"})
    return {}


class _Collect(EntityExtractor):
    extracts = ("form_slots",)

    async def extract(self, state: ChatState) -> dict:
        return {"form_slots": {"item": "假品項"}}


@requires_capability(Capability.LONG_TERM_MEMORY)
class _Remember:
    def __init__(self, fact_store: Any) -> None:
        self.fact_store = fact_store

    async def __call__(self, state: ChatState) -> dict:
        self.fact_store.append("x")
        return {}


_INFERRED: dict[Checkpoint, tuple[Callable[[], Any], str]] = {
    Checkpoint.TOOL_CALLING: (lambda: grant_tools(_tool_node, available={SampleTool.LOOKUP: lookup_item})(), "wiring"),
    Checkpoint.HUMAN_IN_THE_LOOP: (lambda: _ask, "detected"),
    Checkpoint.ENTITY_EXTRACTION: (_Collect, "interface"),
    Checkpoint.LONG_TERM_MEMORY: (lambda: grant(_Remember, long_term_memory=[])(), "wiring"),
}


@pytest.mark.parametrize("checkpoint", list(_INFERRED), ids=lambda c: c.value)
def test_verdict_is_the_same_without_the_declaration(tmp_path: Path, checkpoint: Checkpoint,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    make, basis = _INFERRED[checkpoint]

    node = make()
    _, _, silent = generate(_project(tmp_path, lambda: _graph({"n": node})))
    monkeypatch.setattr(node, "__checkpoints__", [checkpoint], raising=False)
    _, _, said = generate(_project(tmp_path, lambda: _graph({"n": node})))
    assert said["nodes"][0]["checkpoints"] == [checkpoint.value]
    assert _structure(said, checkpoint) == _structure(silent, checkpoint)
    assert (_structure(silent, checkpoint)["state"], _structure(silent, checkpoint)["basis"]) == ("wired", basis)
    assert checkpoint.value not in silent["undeclared"]["checkpoints"]


@pytest.mark.parametrize(("checkpoint", "compile_args"), [
    (Checkpoint.STATE_MANAGEMENT, {}),
    (Checkpoint.SHORT_TERM_MEMORY, {"checkpointer": InMemorySaver()}),
    (Checkpoint.LONG_TERM_MEMORY, {"store": InMemoryStore()}),
])
def test_graph_level_wiring_needs_no_declaration(tmp_path: Path, checkpoint: Checkpoint,
                                                 compile_args: dict[str, Any]) -> None:
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"n": plain}, **compile_args)))
    assert _structure(facts, checkpoint)["state"] == "wired"


def test_memory_not_compiled_in_is_not_wired(tmp_path: Path) -> None:
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"n": plain})))
    assert _structure(facts, Checkpoint.SHORT_TERM_MEMORY)["state"] == "undeclared"


def test_bare_declaration_is_not_wired(tmp_path: Path) -> None:
    @implements(Checkpoint.HALLUCINATION)
    async def says_so(state: ChatState) -> dict:
        return {}

    md, _, facts = generate(_project(tmp_path, lambda: _graph({"n": says_so})))
    assert _structure(facts, Checkpoint.HALLUCINATION)["state"] == "declared"
    assert "宣告，未由結構保證" in _row(md, "12 幻覺")


class _Citations(CitationGate):
    async def cited(self, state: ChatState) -> CitedAnswer:
        return CitedAnswer(citations=(), sources=())

    async def deliver(self, state: ChatState, report: CitationReport) -> dict:
        return {}

    async def withhold(self, state: ChatState, report: CitationReport) -> dict:
        return {}


def test_graph_with_citation_gate_is_wired(tmp_path: Path) -> None:
    gate = _Citations(on_missing=CitationAction.BLOCK)
    md, _, facts = generate(_project(tmp_path, lambda: _graph({"n": plain, "check": gate})))
    found = _structure(facts, Checkpoint.HALLUCINATION)
    assert (found["state"], found["provider"], found["nodes"]) == ("wired", "agent-kit", ["check"])
    assert "✅ 有接上" in _row(md, "12 幻覺")
    assert "hallucination" not in facts["undeclared"]["checkpoints"]


def test_graph_without_citation_gate_is_missing_and_still_undeclared(tmp_path: Path) -> None:
    """改判「沒接上」不能讓 `--require-declared` 少擋一項。"""
    md, _, facts = generate(_project(tmp_path, lambda: _graph({"n": plain})))
    assert _structure(facts, Checkpoint.HALLUCINATION)["state"] == "missing"
    assert "❌ 沒接上" in _row(md, "12 幻覺")
    assert any("幻覺" in e for e in undeclared_errors(facts))


def test_citation_gate_in_a_nested_subgraph_is_found(tmp_path: Path) -> None:
    """文件的節點表只展開一層，更裡面的查核節點也要算。"""
    inner = _graph({"check": _Citations(on_missing=CitationAction.BLOCK)})
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"outer": _graph({"mid": inner})})))
    assert _structure(facts, Checkpoint.HALLUCINATION)["state"] == "wired"


# ── IntentRouter 的接點 ──────────────────────────────────────────────


class _Classifier:
    async def classify(self, text: str) -> Any:
        raise NotImplementedError


class _Interceptor:
    async def check(self, state: Any) -> Any:
        return None


def _router(**kwargs: Any) -> IntentRouter:
    return IntentRouter({"chat": build_static_reply_subgraph("固定回覆", label="閒聊")}, "chat", InMemorySaver(), **kwargs)


_SEAMS = (Checkpoint.INTENT_RECOGNITION, Checkpoint.CONFIDENCE_SCORE, Checkpoint.GUARDRAILS)


def test_router_seams_without_anything_injected_are_missing(tmp_path: Path) -> None:
    """kit 的節點一定在圖上、一定貼了宣告；沒注入東西就沒有作用，不能算有做。"""
    _, _, facts = generate(_project(tmp_path, _router))
    assert {_structure(facts, c)["state"] for c in _SEAMS} == {"missing"}
    assert not any("意圖識別" in e or "護欄" in e for e in undeclared_errors(facts))   # 不因此多擋


def test_router_seams_with_injection_are_wired(tmp_path: Path) -> None:
    agent = _router(intent_classifier=_Classifier(), turn_interceptors=(_Interceptor(),),
                    callbacks=[BaseCallbackHandler()])
    _, _, facts = generate(_project(tmp_path, lambda: agent))
    assert {_structure(facts, c)["state"] for c in (*_SEAMS, Checkpoint.OBSERVABILITY)} == {"wired"}


# ── 宣告與結構並存 ───────────────────────────────────────────────────


def test_partial_declaration_is_not_overridden_by_wiring(tmp_path: Path) -> None:
    config = '[[partial_checkpoints]]\ncheckpoint = "state_management"\npending = "還沒做到期清理"\n'
    _, _, facts = generate(_project(tmp_path, lambda: _graph({"n": plain}), config))
    assert _structure(facts, Checkpoint.STATE_MANAGEMENT)["state"] == "partial"


def test_not_applicable_but_wired_is_listed_as_conflict(tmp_path: Path) -> None:
    config = '[[not_applicable_checkpoints]]\ncheckpoint = "human_in_the_loop"\nreason = "不問人"\n'
    md, _, facts = generate(_project(tmp_path, lambda: _graph({"n": _ask}), config))
    assert facts["checkpoints"]["conflicts"] == ["human_in_the_loop"]
    assert "以程式為準）：7 人機協作" in md


def test_rows_that_need_work_come_first_and_section_sits_after_stages(tmp_path: Path) -> None:
    config = '[[non_node_checkpoints]]\ncheckpoint = "evaluation"\nwhere = "部署前"\n'
    md, _, _ = generate(_project(tmp_path, lambda: _graph({"n": plain}), config))
    assert md.index("## 階段") < md.index("## 檢查點") < md.index("## 一、人工宣告來源")
    assert md.index("| 11 評估") < md.index("| 4 狀態管理")


async def test_entity_extractor_rejects_fields_it_did_not_name() -> None:
    class Sloppy(EntityExtractor):
        extracts = ("form_slots",)

        async def extract(self, state: Any) -> dict:
            return {"intent": "x"}

    with pytest.raises(ValueError, match="intent"):
        await Sloppy()({})
    with pytest.raises(TypeError):
        type("NoBody", (EntityExtractor,), {"extracts": ("form_slots",)})()   # 沒寫 extract 建不出來


def test_every_node_marker_on_call_is_readable_from_the_object() -> None:
    class Says(NodeBase):
        @text_reply_node
        async def __call__(self, state: Any) -> dict:
            return {}

    class Silent(Says):
        async def __call__(self, state: Any) -> dict:
            return {}

    assert collect_text_reply_nodes(_graph({"n": Says()})) == {"n"}
    assert collect_text_reply_nodes(_graph({"n": Silent()})) == set()   # 覆寫了就要重新宣告
    assert not hasattr(Says(), "__wrapped__")


async def test_node_objects_run_in_the_graph() -> None:
    out = await _graph({"n": _Collect()}).ainvoke({"messages": []})
    assert out["form_slots"] == {"item": "假品項"}


# ── 模型物件有沒有帶護欄層 ───────────────────────────────────────────


def _asks(llm: Any) -> Any:
    @node_io(summary="問模型", label="問模型", reads=("messages",))
    async def ask(state: ChatState) -> dict:
        return {"messages": [await llm.ainvoke(state["messages"])]}

    return ask


_GUARD = ModelGuard(FakeMasker({"測試甲": "PERSON"}))
_BARE = FakeToolCallingModel()


def test_guarded_model_is_wired(tmp_path: Path) -> None:
    llm = _GUARD.wrap(_BARE)
    nodes = {"a": _asks(llm), "b": _asks(llm.bind(stop=["x"])), "other": plain}
    _, _, facts = generate(_project(tmp_path, lambda: _graph(nodes)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert (found["state"], found["basis"], found["nodes"]) == ("wired", "wiring", ["a", "b"])
    assert "guardrails" not in facts["undeclared"]["checkpoints"]


def test_bare_model_is_missing_and_still_counts_as_undeclared(tmp_path: Path) -> None:
    md, _, facts = generate(_project(tmp_path, lambda: _graph({"a": _asks(_BARE), "other": plain})))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert (found["state"], found["nodes"]) == ("missing", ["a"])
    assert "❌ 沒接上" in _row(md, "8 護欄")
    assert "guardrails" in facts["undeclared"]["checkpoints"]   # 原本會擋的照樣擋


def test_one_bare_model_among_guarded_ones_is_missing(tmp_path: Path) -> None:
    nodes = {"a": _asks(_GUARD.wrap(_BARE)), "new": _asks(_BARE)}
    _, _, facts = generate(_project(tmp_path, lambda: _graph(nodes)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert (found["state"], found["nodes"]) == ("missing", ["new"])


_SPEC = LlmSpec(LlmProvider.OPENAI_COMPATIBLE, "m", "test-key", "https://llm.example.org/v1")


def _asks_role(roles: LlmRoles) -> Any:
    @node_io(summary="問角色", label="問角色", reads=("messages",))
    async def ask(state: ChatState) -> dict:
        return {"messages": [await roles.get("agent").ainvoke(state["messages"])]}

    return ask


@pytest.mark.parametrize("bad", [
    lambda: _asks(_BARE.with_fallbacks([_BARE])),
    lambda: _asks(_GUARD.wrap(_BARE).with_fallbacks([_BARE])),
    lambda: _asks(_BARE.with_structured_output({"title": "x", "type": "object", "properties": {}}, include_raw=True)),
    lambda: create_agent(_GUARD.wrap(_BARE), middleware=[SummarizationMiddleware(model=_BARE)]),
    lambda: _asks_role(LlmRoles({"agent": _SPEC})),
    lambda: _asks(ModelGuard(output_checks=[lambda m: None]).wrap(_BARE)),   # 有檢查、沒遮罩
], ids=["fallbacks", "bare-fallback", "include-raw", "middleware", "roles", "check-only"])
def test_bare_model_hidden_inside_something_is_not_green(tmp_path: Path, bad: Callable[[], Any]) -> None:
    nodes = {"a": _asks(_GUARD.wrap(_BARE)), "bad": bad()}
    _, _, facts = generate(_project(tmp_path, lambda: _graph(nodes)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert found["state"] == "missing"
    assert found["nodes"] and all(n.startswith("bad") for n in found["nodes"])


def test_guarded_roles_and_partial_output_checks_are_wired(tmp_path: Path) -> None:
    both = ModelGuard(FakeMasker({"測試甲": "PERSON"}), output_checks=[lambda m: None])
    nodes = {"a": _asks_role(LlmRoles({"agent": _SPEC}, guard=_GUARD)), "b": _asks(both.wrap(_BARE))}
    _, _, facts = generate(_project(tmp_path, lambda: _graph(nodes)))
    found = _structure(facts, Checkpoint.GUARDRAILS)
    assert found["state"] == "wired" and "輸出檢查" not in found["detail"]   # 只說每個都有的
