"""v0.5.0 新增的宣告型別：tool 存取、護欄、標準出處、slot、產生器設定、不變量。"""
from __future__ import annotations

from enum import Enum
from typing import Any

import pytest

from dev.contracts.doc_config import GeneratorConfig
from dev.contracts.guardrail import (
    GuardrailPolicies,
    Locator,
    Policy,
    Rail,
    enforced_guardrails,
    guardrails_asserted,
)
from dev.contracts.invariant import (
    CheckKind,
    CoverageLevel,
    InvariantCheck,
    InvariantRegistry,
    InvariantResult,
    InvariantStatus,
    parse_invariants,
)
from dev.contracts.slot import SlotSpec, validate_slots
from dev.contracts.standard_ref import LOCAL, StandardRef, describe_standard
from dev.contracts.tool_access import grant_tools, granted_tools, required_tools, requires_tools


class FakeTool(str, Enum):
    ALPHA = "alpha"
    BETA = "beta"


class FakeGuard(str, Enum):
    SITE_ONE = "site-one"
    RULE_ONE = "rule-one"


# ── tool 存取 ──


def test_grant_tools_passes_only_declared_subset() -> None:
    @requires_tools(FakeTool.ALPHA)
    def factory(tools: dict[Enum, Any]) -> Any:
        def node(state: dict) -> dict:
            return {}

        node.received = tools  # type: ignore[attr-defined]
        return node

    built = grant_tools(factory, available={FakeTool.ALPHA: "a", FakeTool.BETA: "b"})()
    assert built.received == {FakeTool.ALPHA: "a"}
    assert required_tools(factory) == (FakeTool.ALPHA,)
    assert granted_tools(built) == (FakeTool.ALPHA,)


def test_grant_tools_missing_declared_key_raises() -> None:
    @requires_tools(FakeTool.BETA)
    def factory(tools: dict[Enum, Any]) -> object:
        return object()

    with pytest.raises(RuntimeError):
        grant_tools(factory, available={FakeTool.ALPHA: "a"})


def test_requires_tools_rejects_plain_strings() -> None:
    with pytest.raises(TypeError):
        requires_tools("alpha")  # type: ignore[arg-type]


# ── 標準出處 ──


def test_standard_ref_describe() -> None:
    assert describe_standard(LOCAL) == "自訂（LOCAL）"
    assert describe_standard(StandardRef("FAKE-STD", subset=True, note="第 1 節")) == "FAKE-STD（子集）：第 1 節"
    with pytest.raises(ValueError):
        StandardRef(" ")


# ── 護欄 ──


def _policies() -> GuardrailPolicies:
    return GuardrailPolicies({
        FakeGuard.SITE_ONE: Policy(Rail.INPUT, Locator.SITE),
        FakeGuard.RULE_ONE: Policy(Rail.OUTPUT, Locator.RULE),
    })


def test_enforces_rejects_rule_policy() -> None:
    with pytest.raises(ValueError):
        _policies().enforces(FakeGuard.RULE_ONE)


def test_rails_without_policy() -> None:
    assert set(_policies().rails_without_policy()) == {Rail.DIALOG, Rail.TOOL_EXECUTION}


def test_assert_satisfied_resolves_sites_and_marks_subject() -> None:
    policies = _policies()

    @policies.enforces(FakeGuard.SITE_ONE)
    def check_input() -> None:
        return None

    @policies.subject_to(FakeGuard.SITE_ONE, FakeGuard.RULE_ONE)
    class Root:
        pass

    resolved = policies.assert_satisfied(Root, callables=[check_input])
    assert resolved[FakeGuard.RULE_ONE] == ()
    assert len(resolved[FakeGuard.SITE_ONE]) == 1
    assert enforced_guardrails(check_input) == (FakeGuard.SITE_ONE,)
    assert guardrails_asserted(Root)


def test_assert_satisfied_unresolved_site_raises() -> None:
    policies = _policies()

    @policies.subject_to(FakeGuard.SITE_ONE)
    class Root:
        pass

    with pytest.raises(RuntimeError, match="指不到執行點"):
        policies.assert_satisfied(Root)


def test_assert_satisfied_undeclared_site_raises() -> None:
    policies = _policies()

    @policies.enforces(FakeGuard.SITE_ONE)
    def check_input() -> None:
        return None

    @policies.subject_to(FakeGuard.RULE_ONE)
    class Root:
        pass

    with pytest.raises(RuntimeError, match="卻沒宣告"):
        policies.assert_satisfied(Root, callables=[check_input])


def test_assert_satisfied_rejects_undeclared_object() -> None:
    policies = _policies()

    @policies.subject_to(FakeGuard.RULE_ONE)
    class Root:
        pass

    with pytest.raises(RuntimeError, match="未宣告護欄的物件"):
        policies.assert_satisfied(Root, objects=[object()])


# ── slot ──


def test_slot_validation() -> None:
    slot = SlotSpec("fake_field", required=True, resolution="free_text", description="假欄位")
    assert validate_slots((slot,), "x") == (slot,)
    with pytest.raises(ValueError):
        SlotSpec("", required=True, resolution="free_text", description="假")
    with pytest.raises(ValueError):
        validate_slots((slot, slot), "x")
    with pytest.raises(TypeError):
        validate_slots([], "x")


# ── 產生器設定 ──


def test_generator_config_from_mapping() -> None:
    cfg = GeneratorConfig.from_mapping({
        "title": "假助手",
        "prompts": [{"module": "fake.mod", "name": "PROMPT"}],
        "non_node_checkpoints": [{"checkpoint": "evaluation", "where": "假位置", "standard": "FAKE-STD"}],
        "not_applicable_checkpoints": [{"checkpoint": "planning", "reason": "假理由"}],
    })
    assert cfg.non_node_checkpoints[0].standard == StandardRef("FAKE-STD")
    assert cfg.requirement_doc is None


@pytest.mark.parametrize("data, message", [
    ({"title": "假", "unknown_key": 1}, "不認得的鍵"),
    ({"title": "假", "non_node_checkpoints": [{"checkpoint": "nope", "where": "x"}]}, "不是檢查點 id"),
    ({"title": "假",
      "non_node_checkpoints": [{"checkpoint": "planning", "where": "x"}],
      "not_applicable_checkpoints": [{"checkpoint": "planning", "reason": "y"}]}, "同時出現"),
    ({"title": "假", "not_applicable_checkpoints": [{"checkpoint": "planning", "reason": " "}]}, "空白"),
    ({"title": "假", "unverifiable_checkpoints": [
        {"checkpoint": "planning", "category": "nope", "reason": "x"}]}, "category"),
    ({"title": "假", "unverifiable_checkpoints": [
        {"checkpoint": "planning", "category": "other", "reason": "x"}] * 2}, "重複登記"),
])
def test_generator_config_rejects(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        GeneratorConfig.from_mapping(data)


# ── 不變量 ──


def test_parse_invariants() -> None:
    specs = parse_invariants({"invariants": [
        {"id": "fake-auto", "statement": "假斷言", "check": "auto", "requirements": ["R-001"]},
        {"id": "fake-manual", "statement": "假斷言", "check": "manual", "manual_status": "PASS"},
    ]})
    assert [s.check for s in specs] == [CheckKind.AUTO, CheckKind.MANUAL]
    assert specs[1].manual_status is InvariantStatus.PASS


@pytest.mark.parametrize("rows", [
    [{"id": "a", "statement": "s", "check": "auto", "manual_status": "PASS"}],
    [{"id": "a", "statement": "s", "check": "auto", "extra": 1}],
    [{"id": "a", "statement": "s", "check": "auto"}, {"id": "a", "statement": "s", "check": "auto"}],
])
def test_parse_invariants_rejects(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError):
        parse_invariants({"invariants": rows})


def test_invariant_check_and_registry() -> None:
    def run(ctx: object) -> InvariantResult:
        return InvariantResult(InvariantStatus.PASS)

    check = InvariantCheck(run=run, coverage=CoverageLevel.STATIC_PROXY, verifies="假")
    with pytest.raises(ValueError):
        InvariantCheck(run=run, coverage=CoverageLevel.MANUAL, verifies="假")
    with pytest.raises(ValueError):
        InvariantCheck(run=run, coverage=CoverageLevel.STATIC_PROXY, verifies="")
    one = InvariantRegistry({"a": check})
    assert set(one.merged(InvariantRegistry({"b": check})).checks()) == {"a", "b"}
    with pytest.raises(ValueError):
        one.merged(InvariantRegistry({"a": check}))
