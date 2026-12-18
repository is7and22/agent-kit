"""由粗到細的四段：一句話、脈絡、階段、每階段的節點。三種形狀各一張虛構的圖：

1. 批次流水線加評審改寫迴圈（含平行與三條失敗分支）
2. 對話，先分意圖再進不同 flow
3. 模型自己選工具的迴圈
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat.flow_builders import build_react_subgraph, build_static_reply_subgraph
from dev.chat.intent_router import IntentRouter
from dev.contracts import Effect, domain_tool
from dev.contracts.external_call import ExternalDataFlow
from dev.contracts.node_io import node_io, route_labels
from dev.graphdoc import GraphDocProject
from dev.graphdoc.check import generate
from dev.prompts import Prompt, PromptLibrary, load_prompt

PROMPT_FILES = ("write.prompt", "review.prompt", "answer.prompt")


class BatchState(TypedDict, total=False):
    text: str


class _ToolLlm(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


def _llm() -> _ToolLlm:
    return _ToolLlm(messages=iter([AIMessage(content="假")]))


@domain_tool(effect=Effect.READ)
def read_page(name: str) -> str:
    """讀一頁假資料。"""
    return name


@domain_tool(effect=Effect.UI)
def show_card(name: str) -> str:
    """在畫面上顯示一張假卡片。"""
    return name


def _project(tmp_path: Path, build: Callable[[], Any], config: str = "", labels: str = "",
             tools: tuple[Any, ...] = ()) -> GraphDocProject:
    (tmp_path / "prompts").mkdir(exist_ok=True)
    for name in PROMPT_FILES:
        (tmp_path / "prompts" / name).write_text(f"假提示詞 {name}\n", encoding="utf-8")
    files = ", ".join(f'{{ path = "prompts/{name}" }}' for name in PROMPT_FILES)
    head = f'title = "假助手"\nprompt_files = [{files}]\n'
    if labels:
        (tmp_path / "labels.toml").write_text(labels, encoding="utf-8")
        head += 'node_labels = "labels.toml"\n'
    (tmp_path / "graphdoc.toml").write_text(head + config, encoding="utf-8")
    return GraphDocProject(slug="shape", config_path=tmp_path / "graphdoc.toml", build_agent=build,
                           tools=lambda: tools)


def _chart(md: str, heading: str) -> list[str]:
    """某一段的 mermaid 內容，去縮排。"""
    body = md[md.index(f"{heading}\n"):]
    body = body[body.index("```mermaid\n") + len("```mermaid\n"):]
    return [line.strip() for line in body[:body.index("```")].splitlines()]


def _arrows(chart: list[str]) -> list[str]:
    return [line for line in chart if "-->" in line or "-.->" in line]


def _edges(facts: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {(e["source"], e["target"], e["kind"]) for e in facts["stages"]["edges"]}


def _kinds(facts: dict[str, Any]) -> dict[str, str]:
    return {n["id"]: n["kind"] for n in facts["nodes"]}


# ── 形狀 1：批次流水線加評審改寫 ──────────────────────────────────────────


def _batch_graph(tmp_path: Path) -> Callable[[], Any]:
    def build() -> Any:
        llm = _llm()
        prompts = PromptLibrary(tmp_path / "prompts")
        review_prompt: Prompt = load_prompt("review", tmp_path / "prompts")

        async def load(state: BatchState) -> dict:
            return {}

        async def part_a(state: BatchState) -> dict:
            return {}

        async def part_b(state: BatchState) -> dict:
            return {}

        @node_io(summary="寫出一版假草稿", label="寫稿")
        async def write(state: BatchState) -> dict:
            await llm.ainvoke([prompts.load("write").message()])
            return {}

        async def review(state: BatchState) -> dict:
            await review_prompt.traced(llm).ainvoke("假")
            return {}

        async def revise(state: BatchState) -> dict:
            return {}

        async def save(state: BatchState) -> dict:
            return {}

        async def fail(state: BatchState) -> dict:
            return {}

        @route_labels({"ok": "讀得到", "fail": "讀不到"})
        def after_load(state: BatchState) -> str:
            return "ok"

        @route_labels({"ok": "寫得出來", "fail": "寫不出來"})
        def after_write(state: BatchState) -> str:
            return "ok"

        @route_labels({"pass": "通過", "again": "評審沒過", "fail": "評審失敗"})
        def after_review(state: BatchState) -> str:
            return "pass"

        g = StateGraph(BatchState)
        for node in (load, part_a, part_b, write, review, revise, save, fail):
            g.add_node(node.__name__, node)
        g.add_edge(START, "load")
        g.add_conditional_edges("load", after_load, {"ok": "part_a", "fail": "fail"})
        g.add_edge("load", "part_b")
        g.add_edge(["part_a", "part_b"], "write")
        g.add_conditional_edges("write", after_write, {"ok": "review", "fail": "fail"})
        g.add_conditional_edges("review", after_review, {"pass": "save", "again": "revise", "fail": "fail"})
        g.add_edge("revise", "review")
        g.add_edge("save", END)
        g.add_edge("fail", END)
        return g.compile()

    return build


def _labels(groups: dict[str, str]) -> str:
    return "".join(f'[nodes.{node}]\nlabel = "假{node}"\ngroup = "{group}"\n' for node, group in groups.items())


BATCH_LABELS = _labels({
    "load": "準備", "part_a": "準備", "part_b": "準備", "write": "寫稿", "revise": "寫稿",
    "review": "評審", "save": "收尾", "fail": "收尾",
})


def test_batch_stage_chart_keeps_the_loop_and_one_failure_line(tmp_path: Path) -> None:
    """會紅：照節點圖縮小（三條失敗線）、改寫迴圈被當成重複邊併掉、平行的兩個節點各畫一條。"""
    md, _, facts = generate(_project(tmp_path, _batch_graph(tmp_path), labels=BATCH_LABELS))
    assert _edges(facts) == {
        ("準備", "寫稿", "flow"), ("寫稿", "評審", "flow"), ("評審", "收尾", "flow"), ("評審", "寫稿", "loop")}
    assert facts["stages"]["failure"] == {
        "nodes": ["fail"], "source": "inferred", "from": ["準備", "寫稿", "評審"], "to": []}

    chart = _chart(md, "## 階段")
    arrows = _arrows(chart)
    assert len(arrows) == 3 + 1 + 1   # 階段間的邊＋一條失敗＋迴圈
    assert [a for a in arrows if "failed" in a] == ['flow -->|"失敗"| failed']
    assert [a for a in arrows if a.startswith("s2 -.->")] == ['s2 -.->|"評審沒過"| s1']
    assert not any("假load" in line or "part_a" in line for line in chart)   # 不畫節點


def test_stages_fall_back_to_phase_in_flow_direction(tmp_path: Path) -> None:
    """會紅：照節點登記的順序排，提早結束的「收尾」跑到「處理」前面。"""
    def build() -> Any:
        def node(name: str, phase: str) -> Any:
            @node_io(summary="假節點", label=name, phase=phase)
            async def run(state: BatchState) -> dict:
                return {}
            return name, run

        g = StateGraph(BatchState)
        for name, phase in (("load", "準備"), ("empty", "收尾"), ("work", "處理"), ("check", "檢查")):
            g.add_node(*node(name, phase))
        g.add_edge(START, "load")
        g.add_conditional_edges("load", lambda s: "some", {"none": "empty", "some": "work"})
        g.add_edge("work", "check")
        g.add_conditional_edges("check", lambda s: "ok", {"ok": "empty", "again": "work"})
        g.add_edge("empty", END)
        return g.compile()

    _, _, facts = generate(_project(tmp_path, build))
    assert facts["stages"]["source"] == "phase"
    assert [s["name"] for s in facts["stages"]["items"]] == ["準備", "處理", "檢查", "收尾"]
    assert [e for e in _edges(facts) if e[2] == "loop"] == [("檢查", "處理", "loop")]


def test_failure_from_one_stage_starts_at_that_stage(tmp_path: Path) -> None:
    """全部在一個階段（沒宣告分區）：三條失敗分支還是一條，迴圈畫成指到自己。"""
    md, _, facts = generate(_project(tmp_path, _batch_graph(tmp_path)))
    stages = facts["stages"]
    assert stages["source"] == "whole"
    assert [s["name"] for s in stages["items"]] == ["整個流程"]
    assert _arrows(_chart(md, "## 階段")) == ["s0 -.-> s0", 's0 -->|"失敗"| failed']
    assert facts["pattern"] is None and "代理模式" not in md


def test_declared_failure_nodes_win_over_names(tmp_path: Path) -> None:
    project = _project(tmp_path, _batch_graph(tmp_path), 'failure_nodes = ["save"]\n', BATCH_LABELS)
    _, _, facts = generate(project)
    assert facts["stages"]["failure"]["nodes"] == ["save"]
    assert facts["stages"]["failure"]["source"] == "declared"
    bad = _project(tmp_path, _batch_graph(tmp_path), 'failure_nodes = ["nope"]\n')
    with pytest.raises(ValueError, match="nope"):
        generate(bad)


def test_registered_prompt_makes_the_node_a_model_node(tmp_path: Path) -> None:
    """會紅：只讀宣告。宣告寫規則，程式用了登記的提示詞，以程式為準並列出衝突。"""
    config = '[node_kinds]\nwrite = "rule"\nload = "rule"\nreview = "mixed"\n'
    md, _, facts = generate(_project(tmp_path, _batch_graph(tmp_path), config, BATCH_LABELS))
    nodes = {n["id"]: n for n in facts["nodes"]}
    assert (nodes["write"]["kind"], nodes["write"]["kind_source"], nodes["write"]["prompts"]) == (
        "model", "inferred", ["write"])
    assert nodes["review"]["prompts"] == ["review"]
    assert nodes["review"]["kind"] == "mixed"        # 推得出一半、宣告另一半，不算衝突
    assert (nodes["load"]["kind"], nodes["load"]["kind_source"]) == ("rule", "declared")
    assert nodes["save"]["kind"] == "none"           # 推不出也沒宣告
    assert facts["kind_conflicts"] == [{"node": "write", "inferred": "model", "declared": "rule"}]
    assert "- `write`：宣告規則，程式是模型" in md
    assert "| `write` | 寫出一版假草稿 | 模型 | `write` |" in md


def test_unknown_node_or_stage_in_config_fails(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="nope"):
        generate(_project(tmp_path, _batch_graph(tmp_path), '[node_kinds]\nnope = "rule"\n'))
    with pytest.raises(ValueError, match="沒有這區"):
        generate(_project(tmp_path, _batch_graph(tmp_path), '[stage_notes]\n"沒有這區" = "假"\n', BATCH_LABELS))


def test_declared_context_pattern_and_notes_are_rendered(tmp_path: Path) -> None:
    config = (
        'pattern = "evaluator-optimizer"\n'
        '[context]\nsummary = "把假資料寫成一份假報告。"\n'
        'inputs = [{ name = "假資料", note = "一批文字" }]\n'
        'outputs = [{ name = "假報告", note = "一份文字" }]\n'
        'externals = [{ name = "假資料庫", note = "讀資料", covers = ["read_page", "gone"] }]\n'
        '[stage_notes]\n"評審" = "不過就退回改寫。"\n'
    )
    md, _, facts = generate(_project(tmp_path, _batch_graph(tmp_path), config, BATCH_LABELS, (read_page,)))
    assert "## 一句話\n\n把假資料寫成一份假報告。\n\n代理模式：評審與改寫" in md
    assert "### 評審\n\n不過就退回改寫。\n" in md
    assert facts["context"]["undeclared"] == []
    assert facts["context"]["unmatched"] == ["gone"]

    chart = _chart(md, "## 脈絡")
    assert [line for line in chart if '"' in line] == [
        'agent["假助手"]', 'i0(["假資料"])', 'o0(["假報告"])', 'x0("假資料庫")']
    assert len(_arrows(chart)) == 3
    for node in facts["nodes"]:   # 脈絡圖沒有任何內部節點
        assert not any(node["id"] in line or f"假{node['id']}" in line for line in chart)


# ── 形狀 2：先分意圖再進不同 flow ────────────────────────────────────────


def _routing_agent() -> IntentRouter:
    flows = {"ask": build_static_reply_subgraph("假", label="回答問題"),
             "small_talk": build_static_reply_subgraph("假", label="閒聊")}
    return IntentRouter(flows=flows, default_flow="ask", checkpointer=InMemorySaver())


def test_routing_agent_without_declarations_shows_the_fork_and_each_flow(tmp_path: Path) -> None:
    """會紅：預設把整張圖收成一個階段、分流的階段沒標出來、脈絡沒有輸入輸出。"""
    md, _, facts = generate(_project(tmp_path, _routing_agent))
    stages = facts["stages"]
    assert stages["source"] == "flow"
    assert [(s["id"], s["name"], s["routing"]) for s in stages["items"]] == [
        ("_before", "分流", True), ("ask", "ask", False), ("small_talk", "small_talk", False),
        ("_after", "收尾", False)]
    assert {("_before", "ask", "flow"), ("_before", "small_talk", "flow")} <= _edges(facts)
    assert all(e["kind"] == "flow" for e in stages["edges"])
    assert 's0{{"分流"}}' in _chart(md, "## 階段")
    assert [i["name"] for i in facts["context"]["inputs"]] == ["使用者訊息"]
    assert [o["name"] for o in facts["context"]["outputs"]] == ["回答"]


def test_routing_agent_with_groups_uses_the_group_names(tmp_path: Path) -> None:
    labels = '[groups.entry]\nlabel = "判斷要做什麼"\n[groups.qa]\nlabel = "回答"\n[groups.talk]\nlabel = "聊天"\n'
    for node, group in (("intercept_turn", "entry"), ("intercept_reply", "entry"), ("classify_intent", "entry"),
                        ("ask", "qa"), ("small_talk", "talk"), ("confirm_client_tool_calls", "entry")):
        labels += f'[nodes.{node}]\nlabel = "假"\ngroup = "{group}"\n'
    _, _, facts = generate(_project(tmp_path, _routing_agent, labels=labels))
    items = {s["id"]: s for s in facts["stages"]["items"]}
    assert {i: s["name"] for i, s in items.items()} == {"entry": "判斷要做什麼", "qa": "回答", "talk": "聊天"}
    assert items["qa"]["nodes"] == ["ask:reply"]   # flow 裡的節點沒寫區，跟著 flow
    assert items["entry"]["routing"] is True


# ── 形狀 3：模型自己選工具 ───────────────────────────────────────────────


def _react_agent() -> Any:
    prompt = "假提示詞 answer.prompt"
    return build_react_subgraph(llm=_llm(), tools=[read_page, show_card], system_prompt=prompt)


def test_tool_loop_agent_lists_tool_systems_and_keeps_the_loop(tmp_path: Path) -> None:
    """會紅：脈絡沒有工具碰到的外部系統、模型與工具來回的迴圈在單一階段裡消失。"""
    md, _, facts = generate(_project(tmp_path, _react_agent))
    assert [e["name"] for e in facts["context"]["externals"]] == ["read_page"]   # 純畫面的工具不算外部服務
    assert facts["stages"]["source"] == "whole"
    assert _edges(facts) == {("_whole", "_whole", "loop")}
    assert _arrows(_chart(md, "## 階段")) == ["s0 -.-> s0"]
    assert _kinds(facts)["model"] == "model" and _kinds(facts)["tools"] == "tool"
    assert next(n for n in facts["nodes"] if n["id"] == "model")["prompts"] == ["answer"]


def test_undeclared_tool_is_listed_next_to_the_declared_context(tmp_path: Path) -> None:
    config = '[context]\nexternals = [{ name = "假系統", note = "假", covers = ["other"] }]\n'
    md, _, facts = generate(_project(tmp_path, _react_agent, config))
    assert [e["name"] for e in facts["context"]["undeclared"]] == ["read_page"]
    assert facts["context"]["unmatched"] == ["other"]
    assert "- `read_page`（工具）" in md


# ── 推論看得多深 ─────────────────────────────────────────────────────────


class _Sender:
    EXTERNAL_DATA_FLOWS = (ExternalDataFlow(provider="假供應商", sends="假文字", why="測試"),)

    def __init__(self, llm: Any) -> None:
        self._llm = llm

    @property
    def never_called(self) -> Any:
        raise AssertionError("推論不得觸發 property")

    async def send(self, text: str) -> None:
        await self._llm.ainvoke(text)


def test_usage_is_found_through_injected_objects_without_running_them(tmp_path: Path) -> None:
    """模型藏在注入的物件裡也推得出；同一個物件只被拿來讀別的屬性時，不算用了模型。"""
    def build() -> Any:
        sender = _Sender(_llm())

        async def sends(state: BatchState) -> dict:
            await sender.send("假")
            return {}

        async def looks(state: BatchState) -> dict:
            return {"text": str(sender.never_called)}

        g = StateGraph(BatchState)
        g.add_node("sends", sends)
        g.add_node("looks", looks)
        g.add_edge(START, "sends")
        g.add_edge("sends", "looks")
        g.add_edge("looks", END)
        return g.compile()

    _, _, facts = generate(_project(tmp_path, build))
    assert _kinds(facts) == {"sends": "model", "looks": "none"}
    assert [(e["name"], e["source"]) for e in facts["context"]["externals"]] == [("假供應商", "inferred")]
    assert facts["context"]["inputs"] == []   # state 沒有 messages，不猜輸入


@pytest.mark.parametrize(("config", "match"), [
    ('pattern = "magic"\n', "magic"),
    ('[node_kinds]\nload = "none"\n', "none"),
    ('[context]\ninput = []\n', "input"),
    ('[context]\ninputs = [{ name = "假" }]\n', "note"),
    ('[context]\nexternals = [{ name = "假", note = "假", covers = "x" }]\n', "covers"),
])
def test_config_shape_errors(tmp_path: Path, config: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        generate(_project(tmp_path, _batch_graph(tmp_path), config))
