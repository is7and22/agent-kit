"""`dev.infra.llm_spec` 與 `dev.infra.llm_factory`。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from langchain_openai import ChatOpenAI

from dev.infra.checkpointer import to_psycopg_conninfo
from dev.infra.llm_factory import LlmGateway, LlmRoles, via_gateway
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm

DIRECT = LlmSpec(
    provider=LlmProvider.OPENAI_COMPATIBLE,
    model="model-direct",
    api_key="test-key",
    api_base="https://llm.example.org/v1",
    temperature=0.3,
    timeout=45,
    streaming=True,
    max_retries=2,
)
GATEWAY = LlmGateway(url="https://gateway.example.org/v1", api_key="test-gateway-key")


def test_build_llm_openai_compatible() -> None:
    llm = build_llm(DIRECT)
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "model-direct"
    assert llm.max_retries == 2


def test_build_llm_google_genai() -> None:
    pytest.importorskip("langchain_google_genai")
    from langchain_google_genai import ChatGoogleGenerativeAI

    llm = build_llm(LlmSpec(provider=LlmProvider.GOOGLE_GENAI, model="model-g", api_key="test-key"))
    assert isinstance(llm, ChatGoogleGenerativeAI)


@pytest.mark.parametrize(
    "override",
    [
        {"model": ""},
        {"api_key": ""},
        {"temperature": 2.1},
        {"timeout": 0},
        {"max_retries": -1},
        {"provider": "openai_compatible"},
    ],
)
def test_llm_spec_rejects_invalid_values(override: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        replace(DIRECT, **override)


@pytest.mark.parametrize("gateway", [None, LlmGateway(url="", api_key="")])
def test_without_gateway_spec_is_unchanged(gateway: LlmGateway | None) -> None:
    assert via_gateway(DIRECT, gateway=gateway, alias="agent-chat") is DIRECT


def test_gateway_rewrites_destination_only() -> None:
    spec = via_gateway(DIRECT, gateway=GATEWAY, alias="agent-chat")
    assert (spec.provider, spec.model, spec.api_key, spec.api_base) == (
        LlmProvider.OPENAI_COMPATIBLE,
        "agent-chat",
        "test-gateway-key",
        "https://gateway.example.org/v1",
    )
    # 角色的性質不被閘道改掉
    assert (spec.temperature, spec.timeout, spec.streaming) == (0.3, 45, True)
    # 重試只留 agent 這一層、一次
    assert spec.max_retries == 1


def test_gateway_requires_alias() -> None:
    with pytest.raises(ValueError):
        via_gateway(DIRECT, gateway=GATEWAY, alias="")


def test_roles_build_lazily_and_cache() -> None:
    roles = LlmRoles({"agent": DIRECT})
    first = roles.get("agent")
    assert roles.get("agent") is first
    assert roles.roles() == ("agent",)


def test_two_role_sets_do_not_share_instances() -> None:
    assert LlmRoles({"agent": DIRECT}).get("agent") is not LlmRoles({"agent": DIRECT}).get("agent")


def test_unknown_role_names_known_ones() -> None:
    with pytest.raises(KeyError, match="agent"):
        LlmRoles({"agent": DIRECT}).get("classifier")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql+asyncpg://u:p@db.example.org/app", "postgresql://u:p@db.example.org/app"),
        ("postgresql+psycopg://u:p@db.example.org/app", "postgresql://u:p@db.example.org/app"),
        ("postgresql://u:p@db.example.org/app", "postgresql://u:p@db.example.org/app"),
    ],
)
def test_conninfo_normalisation(url: str, expected: str) -> None:
    assert to_psycopg_conninfo(url) == expected
