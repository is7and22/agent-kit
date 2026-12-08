"""`dev.infra.log` 與 `dev.infra.llm_errors`。"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator

import httpx
import openai
import pytest
from loguru import logger as loguru_logger

from dev.infra.llm_errors import LlmFailure, classify_failure
from dev.infra.log import configure_logging


@pytest.fixture(autouse=True)
def restore_loguru() -> Iterator[None]:
    yield
    loguru_logger.remove()
    loguru_logger.add(sys.stderr)


def test_configure_logging_sets_level_and_bridges_loguru(caplog: pytest.LogCaptureFixture) -> None:
    log = configure_logging("svc_test")
    assert log.level == logging.INFO
    with caplog.at_level(logging.INFO):
        loguru_logger.info("from kit {}", 1)
        try:
            raise ValueError("bad")
        except ValueError:
            loguru_logger.exception("failed")
    kit = [r for r in caplog.records if r.name == "svc_test.kit"]
    assert [r.getMessage() for r in kit] == ["from kit 1", "failed"]
    assert kit[1].levelno == logging.ERROR and kit[1].exc_info is not None


def test_configure_logging_without_bridge_keeps_loguru(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging("svc_nobridge", level="DEBUG", bridge=False)
    assert logging.getLogger("svc_nobridge").level == logging.DEBUG
    with caplog.at_level(logging.INFO):
        loguru_logger.info("stays in loguru")
    assert not [r for r in caplog.records if r.name == "svc_nobridge.kit"]


def test_configure_logging_rejects_empty_name() -> None:
    with pytest.raises(ValueError):
        configure_logging("")


_REQ = httpx.Request("POST", "https://llm.example.org/v1/chat/completions")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (openai.RateLimitError("limit", response=httpx.Response(429, request=_REQ), body=None), LlmFailure.RATE_LIMITED),
        (openai.APITimeoutError(request=_REQ), LlmFailure.UNAVAILABLE),
        (openai.APIConnectionError(request=_REQ), LlmFailure.UNAVAILABLE),
        (openai.InternalServerError("x", response=httpx.Response(502, request=_REQ), body=None), LlmFailure.UNAVAILABLE),
        (openai.BadRequestError("x", response=httpx.Response(400, request=_REQ), body=None), None),
        (ValueError("x"), None),
    ],
)
def test_classify_failure(exc: BaseException, expected: LlmFailure | None) -> None:
    assert classify_failure(exc) is expected
