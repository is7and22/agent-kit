"""`dev.infra.llm_errors` 的新分類與 `Retry-After` 解析；`build_llm()` 造的型別。"""

from __future__ import annotations

import email.utils
import time

import httpx
import openai
import pytest

from dev.contracts.inference import InferenceModelError, InferenceOverloaded, InferenceTimeout
from dev.infra.llm_errors import LlmFailure, classify_failure, parse_retry_after, to_inference_error
from dev.infra.llm_policy import PolicyChatOpenAI
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm

_REQ = httpx.Request("POST", "https://llm.example.org/v1/chat/completions")


def _status(cls: type[openai.APIStatusError], code: int, headers: dict[str, str] | None = None) -> openai.APIStatusError:
    return cls("x", response=httpx.Response(code, request=_REQ, headers=headers), body=None)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "3"}, 3.0),
        ({"retry-after": "1.5"}, 1.5),
        ({"retry-after-ms": "250", "retry-after": "9"}, 0.25),
        ({"retry-after": "soon"}, None),
        ({}, None),
        (None, None),
    ],
)
def test_parse_retry_after(headers: dict[str, str] | None, expected: float | None) -> None:
    assert parse_retry_after(headers) == expected


def test_parse_retry_after_http_date() -> None:
    later = email.utils.formatdate(time.time() + 30, usegmt=True)
    value = parse_retry_after({"retry-after": later})
    assert value is not None and 25 <= value <= 31


def test_translation_keeps_the_openai_type() -> None:
    exc = _status(openai.RateLimitError, 429, {"retry-after": "3"})
    new = to_inference_error(exc)
    assert isinstance(new, InferenceOverloaded) and isinstance(new, openai.RateLimitError)
    assert (new.retry_after, new.status_code, new.response) == (3.0, 429, exc.response)
    assert classify_failure(new) is LlmFailure.RATE_LIMITED

    busy = to_inference_error(_status(openai.InternalServerError, 503))
    assert isinstance(busy, InferenceOverloaded) and busy.status_code == 503
    assert classify_failure(busy) is LlmFailure.UNAVAILABLE

    other = to_inference_error(_status(openai.InternalServerError, 500))
    assert isinstance(other, InferenceModelError) and not isinstance(other, InferenceOverloaded)

    timeout = to_inference_error(openai.APITimeoutError(request=_REQ))
    assert isinstance(timeout, InferenceTimeout) and isinstance(timeout, openai.APITimeoutError)

    assert to_inference_error(ValueError("x")) is None
    assert to_inference_error(timeout) is timeout


def test_kit_timeout_classifies_as_unavailable() -> None:
    assert classify_failure(InferenceTimeout("x")) is LlmFailure.UNAVAILABLE
    assert classify_failure(InferenceOverloaded("x", status_code=429)) is LlmFailure.RATE_LIMITED


def test_openai_compatible_builds_policy_model() -> None:
    llm = build_llm(LlmSpec(provider=LlmProvider.OPENAI_COMPATIBLE, model="m", api_key="test-key"))
    assert isinstance(llm, PolicyChatOpenAI)


def test_openai_proxy_env_still_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    """設了 OPENAI_PROXY 的部署：自帶 http client 時不能讓 ChatOpenAI 再收 openai_proxy。"""
    monkeypatch.setenv("OPENAI_PROXY", "http://127.0.0.1:3128")
    llm = build_llm(LlmSpec(provider=LlmProvider.OPENAI_COMPATIBLE, model="m", api_key="test-key"))
    assert isinstance(llm, PolicyChatOpenAI)
    assert llm.openai_proxy is None


def test_sync_stream_checks_deadline_between_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    from langchain_core.messages import AIMessageChunk, HumanMessage
    from langchain_core.outputs import ChatGenerationChunk
    from langchain_openai import ChatOpenAI

    from dev.contracts.inference import call_policy

    def slow_chunks(self: object, *args: object, **kwargs: object) -> object:
        for _ in range(100):
            time.sleep(0.05)
            yield ChatGenerationChunk(message=AIMessageChunk(content="x"))

    monkeypatch.setattr(ChatOpenAI, "_stream", slow_chunks)
    # 指向沒人聽的埠：萬一沒走到替換的 _stream 也不會送到外面
    spec = LlmSpec(
        provider=LlmProvider.OPENAI_COMPATIBLE, model="m", api_key="test-key",
        api_base="http://127.0.0.1:9/v1", streaming=True, max_retries=0,
    )
    llm = build_llm(spec)
    got = []
    started = time.monotonic()
    with pytest.raises(InferenceTimeout), call_policy(timeout_s=0.3):
        for chunk in llm.stream([HumanMessage(content="hi")]):
            got.append(chunk)
    assert time.monotonic() - started < 0.6
    assert 0 < len(got) < 100
