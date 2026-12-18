"""`dev.infra.autoconfig`：缺值一次列全、引用端物件與關閉不讀環境變數、生效設定表遮密鑰。"""

from __future__ import annotations

import logging
import os
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from loguru import logger as loguru_logger

from dev.infra import autoconfig as ac
from dev.infra.autoconfig import InfraConfigError, autoconfigure, mask_conninfo, resolve_settings
from dev.infra.llm_fake import FakeToolCallingModel
from dev.infra.mcp_protocol import McpProtocolClient
from dev.infra.security import JwtVerifier

ENV_PREFIXES = ("LLM_", "MCP_", "CHECKPOINT_", "JWT_", "LOG_")

FULL_ENV = {
    "LLM_MODEL": "model-test",
    "LLM_API_KEY": "sk-test-llm-key-123",
    "LLM_BASE_URL": "https://gw:llm-url-pw-321@llm.example.org/v1?api_key=llm-query-key-654",
    "MCP_URL": "http://bot:mcp-url-tok-987@mcp.example.org/mcp?token=mcp-query-tok-210",
    "CHECKPOINT_DB_URL": "postgresql://agent:pw-test-456@db.example.org:5432/agent",
    "JWT_SECRET": "jwt-test-secret-789",
    "LOG_NAME": "test_service",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith(ENV_PREFIXES):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def restore_loguru() -> Any:
    yield
    loguru_logger.remove()
    loguru_logger.add(__import__("sys").stderr)


def _set(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_missing_values_listed_all_at_once() -> None:
    with pytest.raises(InfraConfigError) as e:
        resolve_settings(disable={"checkpointer", "log", "llm"})
    assert e.value.missing == ["MCP_URL", "JWT_SECRET"]
    with pytest.raises(InfraConfigError) as e:
        resolve_settings(disable={"checkpointer", "log"})
    msg = str(e.value)
    for name in ("LLM_MODEL", "LLM_API_KEY", "MCP_URL", "JWT_SECRET"):
        assert name in msg


def test_three_missing_across_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, {k: v for k, v in FULL_ENV.items() if k not in ("LLM_API_KEY", "MCP_URL", "JWT_SECRET")})
    with pytest.raises(InfraConfigError) as e:
        resolve_settings()
    msg = str(e.value)
    assert "LLM_API_KEY" in msg and "MCP_URL" in msg and "JWT_SECRET" in msg


def test_invalid_values_listed_with_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, {"LLM_TEMPERATURE": "hot", "LLM_PROVIDER": "nope", "LOG_LEVEL": "LOUD"})
    with pytest.raises(InfraConfigError) as e:
        resolve_settings()
    assert "LLM_TEMPERATURE" in str(e.value)
    assert "LLM_PROVIDER" in str(e.value)
    assert "LOG_LEVEL" in str(e.value)
    assert "MCP_URL" in e.value.missing


def test_given_llm_object_does_not_read_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # LLM_* 全部清掉，引用端給了 LLM 物件，LLM 那樣不報缺值
    _set(monkeypatch, {k: v for k, v in FULL_ENV.items() if not k.startswith("LLM_")})
    settings = resolve_settings(given={"llm"}, disable={"checkpointer"})
    assert settings.parts["llm"].source == "引用端物件"
    assert "llm" not in settings.values


async def test_given_objects_returned_as_is(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeToolCallingModel()
    mcp = McpProtocolClient(url="http://mcp.example.org/mcp")
    jwt = JwtVerifier(secret="given-secret")
    log = logging.getLogger("given_logger")
    cp: Any = object()
    async with autoconfigure(llm=fake, mcp=mcp, jwt=jwt, log=log, checkpointer=cp) as infra:
        assert infra.llm is fake and infra.mcp is mcp and infra.jwt is jwt and infra.log is log
        assert infra.checkpointer is cp
        assert all(p.source == "引用端物件" for p in infra.settings.parts.values())


def test_disabled_part_does_not_report_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    # 關掉 MCP、不給 MCP 位址：不報缺值
    _set(monkeypatch, {k: v for k, v in FULL_ENV.items() if k != "MCP_URL"})
    settings = resolve_settings(disable={"mcp"})
    assert settings.parts["mcp"].source == "關閉"


def test_disable_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, {k: v for k, v in FULL_ENV.items() if k != "MCP_URL"})
    monkeypatch.setenv("MCP_ENABLED", "0")
    assert resolve_settings().parts["mcp"].source == "關閉"


def test_disable_rejects_unknown_part() -> None:
    with pytest.raises(ValueError, match="disable"):
        resolve_settings(disable={"mpc"})


def test_table_masks_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, FULL_ENV)
    table = resolve_settings().table()
    for secret in (
        "sk-test-llm-key-123",
        "pw-test-456",
        "jwt-test-secret-789",
        "llm-url-pw-321",
        "llm-query-key-654",
        "mcp-url-tok-987",
        "mcp-query-tok-210",
    ):
        assert secret not in table
    assert "agent:***@db.example.org" in table
    assert "api_key=***" in table and "secret=***" in table
    assert "model-test" in table


@pytest.mark.parametrize(
    ("conninfo", "secret", "expected"),
    [
        ("postgresql://u:p4ss@h/db", "p4ss", "postgresql://u:***@h/db"),
        ("postgresql+asyncpg://u:p4ss@h:5432/db?sslmode=require", "p4ss", "postgresql+asyncpg://u:***@h:5432/db?sslmode=require"),
        ("postgresql://u@h/db?password=p4ss", "p4ss", "postgresql://u@h/db?password=***"),
        ("host=h user=u password=p4ss dbname=db", "p4ss", "host=h user=u password=*** dbname=db"),
        ("host=h password='p 4ss' dbname=db", "p 4ss", "host=h password=*** dbname=db"),
        ("postgresql://u:p#ss@h/db", "p#ss", "postgresql://u:***@h/db"),
        ("postgresql://u:p/s?s@h:5432/db", "p/s?s", "postgresql://u:***@h:5432/db"),
        ("https://h/mcp?access_token=t0k&x=1", "t0k", "https://h/mcp?access_token=***&x=1"),
    ],
)
def test_mask_conninfo(conninfo: str, secret: str, expected: str) -> None:
    masked = mask_conninfo(conninfo)
    assert secret not in masked
    assert masked == expected


async def test_autoconfigure_builds_parts(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    _set(monkeypatch, FULL_ENV)
    with caplog.at_level(logging.INFO):
        async with autoconfigure(disable={"checkpointer"}) as infra:
            assert isinstance(infra.llm, ChatOpenAI)
            assert infra.llm.model_name == "model-test"
            assert isinstance(infra.mcp, McpProtocolClient) and infra.mcp.url == FULL_ENV["MCP_URL"]
            assert isinstance(infra.jwt, JwtVerifier) and infra.jwt.secret == FULL_ENV["JWT_SECRET"]
            assert infra.log is logging.getLogger("test_service")
            assert infra.log.level == logging.INFO
            assert infra.checkpointer is None
    # 生效設定表經 loguru 轉進 <服務>.kit，印一次、不含密鑰
    tables = [r for r in caplog.records if r.name == "test_service.kit" and "生效設定" in r.getMessage()]
    assert len(tables) == 1
    assert "sk-test-llm-key-123" not in tables[0].getMessage()


async def test_llm_fake_skips_other_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_FAKE", "1")
    async with autoconfigure(disable={"mcp", "checkpointer", "jwt", "log"}) as infra:
        assert isinstance(infra.llm, FakeToolCallingModel)


async def test_checkpointer_uses_open_postgres_checkpointer(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    sentinel = object()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_open(conninfo: str, **kwargs: Any) -> Any:
        calls.append((conninfo, kwargs))
        yield sentinel

    monkeypatch.setattr(ac, "open_postgres_checkpointer", fake_open)
    _set(monkeypatch, {"CHECKPOINT_DB_URL": FULL_ENV["CHECKPOINT_DB_URL"], "CHECKPOINT_SCHEMA": "agent_cp", "CHECKPOINT_SETUP": "0"})
    async with autoconfigure(disable={"llm", "mcp", "jwt", "log"}) as infra:
        assert infra.checkpointer is sentinel
    assert calls == [(FULL_ENV["CHECKPOINT_DB_URL"], {"max_size": 10, "setup": False, "schema": "agent_cp", "warn_bytes": 256 * 1024})]


async def test_checkpointer_warn_bytes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_open(conninfo: str, **kwargs: Any) -> Any:
        calls.append(kwargs)
        yield object()

    monkeypatch.setattr(ac, "open_postgres_checkpointer", fake_open)
    _set(monkeypatch, {"CHECKPOINT_DB_URL": FULL_ENV["CHECKPOINT_DB_URL"], "CHECKPOINT_WARN_BYTES": "0"})
    async with autoconfigure(disable={"llm", "mcp", "jwt", "log"}):
        pass
    assert calls[0]["warn_bytes"] == 0


def test_fake_model_calls_first_bound_tool() -> None:
    def lookup(q: str) -> str:
        """查詢。"""
        return q

    msg = FakeToolCallingModel().bind_tools([lookup]).invoke([HumanMessage("hi")])
    assert msg.tool_calls[0]["name"] == "lookup"
    assert msg.response_metadata["finish_reason"] == "tool_calls"
    plain = FakeToolCallingModel().invoke([HumanMessage("hi")])
    assert plain.response_metadata["finish_reason"] == "stop"


def test_autoconfig_does_not_import_mcp_sdk() -> None:
    # mcp 是選用安裝 [mcp]：沒裝時自動配置層也要 import 得起來
    import subprocess
    import sys

    code = "import sys, dev.infra.autoconfig; assert 'mcp' not in sys.modules, 'imported mcp'"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_missing_mcp_sdk_reported_with_other_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ac, "_mcp_sdk_missing", lambda: True)
    with pytest.raises(InfraConfigError) as e:
        resolve_settings(disable={"llm", "checkpointer", "log"})
    assert "dev-infra[mcp]" in str(e.value)
    assert e.value.missing == ["MCP_URL", "JWT_SECRET"]


def test_only_autoconfig_reads_env() -> None:
    # 驗收 1：dev.infra 底下只有 autoconfig.py 讀環境變數
    import re
    from pathlib import Path

    src = Path(ac.__file__).parent
    pattern = re.compile(r"os\.environ|getenv")
    hits = sorted(p.name for p in src.glob("*.py") if pattern.search(p.read_text(encoding="utf-8")))
    assert hits == ["autoconfig.py"]
