"""收集：項目 → facts（可 JSON 序列化的 dict）。markdown 只由 facts 產生。

實際路徑：載入設定 → 建圖（替身經項目的 hook）→ 讀宣告與圖 → facts。

排序規則（golden file 要在不同機器、不同 Python 版本逐位元相同）：節點、邊照圖的
順序（LangGraph 依 `add_node` 順序，確定）；tool、不變量依名稱；prompt、slot、擴充
依設定與登記的順序；JSON 的鍵由 `dump_json` 排序。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dev.chat.declare import FlowGraphs, GraphIntrospectable
from dev.chat.intent_router import IntentRouter
from dev.contracts.checkpoint import CHECKPOINT_IDS
from dev.contracts.doc_config import GeneratorConfig
from dev.contracts.graph import flow_names_of
from dev.contracts.slot import validate_slots
from dev.contracts.standard_ref import describe_standard
from dev.graphdoc.context import context_facts, inferred_externals
from dev.graphdoc.flowread import flow_structure, node_ids, route_names, tool_names
from dev.graphdoc.graphread import (
    bound_tool_objects,
    compiled_graph,
    node_runnables,
    raw_mermaid,
    read_graph,
)
from dev.graphdoc.inputs import agent_inputs, inputs_fingerprint
from dev.graphdoc.invariants import (
    InvariantContext,
    builtin_checks,
    evaluate,
    requirement_coverage,
)
from dev.graphdoc.kinds import add_kinds
from dev.graphdoc.labels import flowchart_facts, load_labels, stage_labels
from dev.graphdoc.nodes import declared_checkpoints, node_facts, reply_markers, undeclared_nodes
from dev.graphdoc.project import GraphDocProject, import_ref, load_config, load_invariants
from dev.graphdoc.stages import stage_facts
from dev.graphdoc.structure import add_structure, rule_results
from dev.graphdoc.text import NONE, fingerprint
from dev.prompts import LockEntry, parse_lock, parse_prompt
from dev.graphdoc.tools import tool_facts, undeclared_tools
from dev.graphdoc.usage import Usage, package_of, read_usage

SCHEMA_VERSION = 1


def _prompt_status(name: str, sha: str, lock: dict[str, LockEntry] | None) -> str:
    """評估狀態欄。`未評估` 與鎖檔對不上要看得出來：前者是人選了不跑評估，後者是改了
    提示詞還沒二選一。"""
    if lock is None:
        return NONE
    entry = lock.get(name)
    if entry is None:
        return "鎖檔沒有"
    if entry.sha != sha:
        return f"鎖檔對不上（鎖檔 {entry.sha}）"
    if entry.passed is not None and entry.total is not None:
        return f"{entry.status}（{entry.passed}/{entry.total}）"
    return entry.status


def _prompts(config: GeneratorConfig, base_dir: Path) -> list[dict[str, Any]]:
    lock: dict[str, LockEntry] | None = None
    if config.prompt_lock:
        lock_path = base_dir / config.prompt_lock
        lock = parse_lock(lock_path.read_text(encoding="utf-8") if lock_path.is_file() else None)
    rows = []
    for ref in config.prompts:
        value = import_ref(ref.module, ref.name)
        if not isinstance(value, str):
            raise TypeError(f"prompt {ref.module}.{ref.name} 不是字串，是 {type(value).__name__}")
        # 模組常數不歸鎖檔管（dev-prompts 只認 .prompt 檔），狀態一律「—」
        rows.append({"module": ref.module, "name": ref.name, "sha256": fingerprint(value),
                     "lines": len(value.splitlines()), "status": NONE})
    for file_ref in config.prompt_files:
        path = base_dir / file_ref.path
        prompt = parse_prompt(file_ref.name, path.read_text(encoding="utf-8"), source=str(path))
        rows.append({"module": file_ref.path, "name": prompt.name, "sha256": prompt.sha,
                     "lines": len(prompt.template.splitlines()),
                     "status": _prompt_status(prompt.name, prompt.sha, lock)})
    return rows


def _slots(config: GeneratorConfig) -> list[dict[str, Any]]:
    rows = []
    for ref in config.slots:
        specs = validate_slots(import_ref(ref.module, ref.name), f"{ref.module}.{ref.name}")
        rows.append({"flow": ref.flow, "slots": [
            {"name": s.name, "required": s.required, "resolution": s.resolution,
             "description": s.description} for s in specs]})
    return rows


def _checkpoints(config: GeneratorConfig, nodes: list[dict[str, Any]]) -> dict[str, Any]:
    on_nodes = declared_checkpoints(nodes)
    off_nodes = {c.checkpoint for c in config.non_node_checkpoints}
    off_nodes |= {c.checkpoint for c in config.not_applicable_checkpoints}
    off_nodes |= {c.checkpoint for c in config.partial_checkpoints}
    return {
        "non_node": [{"checkpoint": c.checkpoint, "where": c.where,
                      "standard": describe_standard(c.standard) if c.standard else None}
                     for c in config.non_node_checkpoints],
        "not_applicable": [{"checkpoint": c.checkpoint, "reason": c.reason}
                           for c in config.not_applicable_checkpoints],
        "partial": [{"checkpoint": c.checkpoint, "pending": c.pending}
                    for c in config.partial_checkpoints],
        "undeclared": [cp for cp in CHECKPOINT_IDS if cp not in on_nodes | off_nodes],
    }


def _llm_roles(project: GraphDocProject) -> list[dict[str, Any]] | None:
    if project.llm_roles is None:
        return None
    roles = project.llm_roles()
    rows = []
    for role in roles.roles():
        spec = roles.spec(role)
        provider = getattr(spec, "provider", None)  # 動態取值：LlmSpec 或形狀相同的物件
        rows.append({
            "role": role,
            "provider": getattr(provider, "value", provider),  # 動態取值：enum 或字串
            "model": getattr(spec, "model", None),  # 動態取值：同上
            "temperature": getattr(spec, "temperature", None),  # 動態取值：同上
            "timeout": getattr(spec, "timeout", None),  # 動態取值：同上
        })
    return rows


def _components(agent: Any, nodes: list[dict[str, Any]], edges: list[Any]) -> list[dict[str, Any]]:
    if not isinstance(agent, FlowGraphs):
        return []
    out = []
    for flow in flow_names_of(agent):
        members = [n for n in nodes if n["flow"] == flow]
        ids = {n["id"] for n in members}
        out.append({
            "flow": flow,
            "nodes": [{"id": n["id"], "label": n["label"], "tools": n["tools"]} for n in members],
            "edges": [{"source": e.source, "target": e.target, "label": e.label}
                      for e in edges if e.source in ids],
        })
    return out


def _intents(agent: Any) -> dict[str, Any] | None:
    if not isinstance(agent, IntentRouter):
        return None
    return {
        "flows": list(agent.flow_names),
        "default_flow": agent.default_flow,
        "confidence_threshold": agent.confidence_threshold,
        "fallback_margin_threshold": agent.fallback_margin_threshold,
        "escape_confidence_threshold": agent.escape_confidence_threshold,
        "escape_margin_threshold": agent.escape_margin_threshold,
        "has_llm_fallback": agent.has_llm_fallback,
    }


def _guardrails(project: GraphDocProject) -> dict[str, Any] | None:
    policies = project.guardrail_policies
    if policies is None:
        return None
    return {
        "policies": [{"name": g.value, "rail": p.rail.value, "locator": p.locator.value,
                      "standard": describe_standard(p.standard)}
                     for g, p in sorted(policies.policies().items(), key=lambda kv: kv[0].value)],
        "rails_without_policy": [r.value for r in policies.rails_without_policy()],
    }


def _sources(project: GraphDocProject, config: GeneratorConfig) -> list[dict[str, str]]:
    rows = [{"path": project.config_path.name, "declares": "產生器設定：prompt、slot、非節點檢查點"}]
    if config.invariants:
        rows.append({"path": config.invariants, "declares": "不變量（應該成立的事，含人工複核狀態）"})
    if config.requirement_doc:
        rows.append({"path": config.requirement_doc, "declares": "需求文件（規則編號的來源）"})
    rows += [{"path": f.path, "declares": "提示詞檔"} for f in config.prompt_files]
    if config.prompt_lock:
        rows.append({"path": config.prompt_lock, "declares": "提示詞鎖檔（指紋與評估狀態）"})
    if config.node_labels:
        rows.append({"path": config.node_labels, "declares": "節點標籤（流程圖上的節點名稱、設計節點代號、菱形的判斷）"})
    return rows


def _flowchart(config: GeneratorConfig, base_dir: Path, compiled: Any) -> dict[str, Any]:
    structure = flow_structure(compiled)
    ids = node_ids(structure) if structure is not None else []
    routes = route_names(structure) if structure is not None else []
    tools = tool_names(compiled)
    labels = load_labels(base_dir / config.node_labels, ids, routes, tools) if config.node_labels else None
    return flowchart_facts(structure, ids, routes, config.node_labels, labels, tools)


def _prompt_texts(config: GeneratorConfig, base_dir: Path) -> dict[str, str]:
    """`{登記的提示詞原文: 名稱}`，只用來認出節點手上的字串是哪一份，不進 facts。"""
    texts = {import_ref(r.module, r.name): r.name for r in config.prompts}
    for ref in config.prompt_files:
        prompt = parse_prompt(ref.name, (base_dir / ref.path).read_text(encoding="utf-8"))
        texts[prompt.template] = prompt.name
    return texts


def _usages(project: GraphDocProject, config: GeneratorConfig, compiled: Any,
            xray: int | bool = 1) -> dict[str, Usage]:
    texts = _prompt_texts(config, project.config_path.parent)
    packages = frozenset({"dev", package_of(project.build_agent)})
    return {i: read_usage(r, texts, packages) for i, r in node_runnables(compiled, xray).items()}


def _rule_rows(project: GraphDocProject, config: GeneratorConfig, compiled: Any,
               tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """結構規則逐節點的結果。規則說的是「每個節點」，所以子圖每一層都展開，跟文件的節點表不同。"""
    if not project.structure_rules:
        return []
    every, _ = read_graph(compiled, xray=True)
    nodes = [node_facts(n, project.guardrail_policies) for n in every]
    shown = {n["id"] for n in nodes}
    add_kinds(nodes, _usages(project, config, compiled, xray=True),
              {i: k for i, k in config.node_kinds.items() if i in shown}, reply_markers(every))
    return rule_results(project.structure_rules, every, nodes, tools)


def collect(project: GraphDocProject) -> dict[str, Any]:
    config = load_config(project.config_path)
    base_dir = project.config_path.parent
    agent = project.build_agent()
    compiled = compiled_graph(agent)
    if compiled is None:
        raise TypeError(
            f"{project.slug} 的 build_agent 回傳 {type(agent).__name__}：既不是 FlowGraphs，"
            "也不是已編譯的 LangGraph 圖，讀不到節點上的宣告"
        )
    graph_nodes, edges = read_graph(compiled)
    nodes = [node_facts(n, project.guardrail_policies) for n in graph_nodes]
    catalog, bound = project.tools(), bound_tool_objects(compiled)
    tools = tool_facts(catalog, bound, nodes)
    inputs = agent_inputs(project, config, read_graph(compiled, xray=True)[0], [*catalog, *bound.values()])
    specs = load_invariants(base_dir / config.invariants) if config.invariants else ()
    registry = builtin_checks().merged(project.invariant_checks)
    ctx = InvariantContext(agent, tuple(graph_nodes), tuple(edges), tuple(tools))
    checkpoints = _checkpoints(config, nodes)
    usages = _usages(project, config, compiled)
    kind_conflicts = add_kinds(nodes, usages, config.node_kinds, reply_markers(graph_nodes))
    add_structure(checkpoints, agent, compiled, config, _rule_rows(project, config, compiled, tools),
                  graph_nodes, nodes, usages)
    flowchart = _flowchart(config, base_dir, compiled)
    group_names, reported = stage_labels(base_dir / config.node_labels) if config.node_labels else ({}, {})
    has_flows = isinstance(agent, (GraphIntrospectable, FlowGraphs))
    facts: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "slug": project.slug,
        "title": config.title,
        "sources": _sources(project, config),
        "prompts": _prompts(config, base_dir),
        "nodes": nodes,
        "checkpoints": checkpoints,
        "invariants": evaluate(specs, registry, ctx),
        "requirement_coverage": requirement_coverage(
            config.requirement_doc, config.requirement_pattern, base_dir, specs),
        "slots": _slots(config),
        "tools": tools,
        "graph_errors": {
            "outer": ("IntentRouter：事件串流最外層捕捉例外，送出 error 事件收尾"
                      if isinstance(agent, IntentRouter) else None),
            "retries": [{"node": n["id"], "max_attempts": n["retry_attempts"]}
                        for n in nodes if n["retry_attempts"]],
        },
        "llm_roles": _llm_roles(project),
        "guardrails": _guardrails(project),
        "components": _components(agent, nodes, edges),
        "raw_graph": raw_mermaid(compiled),
        "flowchart": flowchart,
        "context": context_facts(
            config.context, inferred_externals(tools, reported, nodes, usages), compiled),
        "pattern": config.pattern,
        "stages": stage_facts(flowchart, nodes, config, group_names, isinstance(agent, FlowGraphs)),
        "kind_conflicts": kind_conflicts,
        "inputs": inputs,
        "inputs_fingerprint": inputs_fingerprint(inputs),
        "intents": _intents(agent),
        "flows": flow_names_of(agent) if has_flows else [],
        "extensions": {s.key: s.collect(agent) for s in project.sections},
        "undeclared": {
            "nodes": undeclared_nodes(nodes),
            "tools": undeclared_tools(tools),
            "checkpoints": checkpoints["undeclared"],
        },
    }
    # 擴充段落的資料要能序列化；不能的話在這裡就 raise，不等寫檔
    return json.loads(json.dumps(facts, ensure_ascii=False))


def default_paths(out_dir: Path, slug: str) -> tuple[Path, Path]:
    return out_dir / f"{slug}.md", out_dir / f"{slug}.facts.json"
