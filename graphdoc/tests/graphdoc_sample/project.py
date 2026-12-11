"""範例 agent 的 `GraphDocProject`。測試經 `make_project(Variant(...))` 造出變化版。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from dev.contracts.invariant import (
    CoverageLevel,
    InvariantCheck,
    InvariantRegistry,
    InvariantResult,
    InvariantStatus,
)
from dev.graphdoc import ExtraSection, GraphDocProject
from dev.infra.llm_factory import LlmRoles
from dev.infra.llm_spec import LlmProvider, LlmSpec
from graphdoc_sample.agent import POLICIES, Variant, build_agent, catalog

HERE = Path(__file__).parent


def _write_tools_idempotent(ctx: Any) -> InvariantResult:
    bad = sorted(t["name"] for t in ctx.tools if t["effect"] == "write" and not t["idempotent"])
    if bad:
        return InvariantResult(InvariantStatus.VIOLATED, "沒有宣告 idempotent：" + "、".join(bad))
    return InvariantResult(InvariantStatus.PASS)


CHECKS = InvariantRegistry({
    "write-tools-idempotent": InvariantCheck(
        run=_write_tools_idempotent,
        coverage=CoverageLevel.STATIC_PROXY,
        verifies="讀 tool 的 @domain_tool 宣告；宣告的 idempotent 是否真的成立看不到",
    ),
})


def _roles() -> LlmRoles:
    return LlmRoles({
        "reply": LlmSpec(provider=LlmProvider.OPENAI_COMPATIBLE, model="fake-model", api_key="fake-key"),
    })


def _flow_count(agent: Any) -> dict[str, int]:
    return {"flows": len(agent.flow_names)}


def _render_flow_count(data: dict[str, int]) -> list[str]:
    return [f"這個範例有 {data['flows']} 個 flow。"]


def make_project(variant: Variant = Variant()) -> GraphDocProject:
    return GraphDocProject(
        slug="sample_agent",
        config_path=HERE / "graphdoc.toml",
        build_agent=lambda: build_agent(variant),
        tools=lambda: catalog(variant),
        llm_roles=_roles,
        guardrail_policies=POLICIES,
        invariant_checks=CHECKS,
        sections=(ExtraSection("flow_count", "flow 數", _flow_count, _render_flow_count),),
    )


PROJECT = make_project()

#: 同一張圖，設定換成帶節點標籤的那份：流程圖的 golden 看這一份
LABELED = GraphDocProject(
    slug="sample_agent_labeled",
    config_path=HERE / "labeled" / "graphdoc.toml",
    build_agent=lambda: build_agent(Variant()),
)
