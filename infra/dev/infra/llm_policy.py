"""OpenAI 相容模型的優先序、時限與超載處理。`build_llm()` 造 OpenAI 相容模型時自動套上。

消費端用 `dev.contracts.inference.call_policy()`／`with_call_policy()` 宣告，這裡在送出時讀：

1. **優先序 header**：有宣告就帶 `x-inference-priority`，沒宣告不帶
2. **時限**：每次送出（含 SDK 的重試）先看剩多少時間；已過就不送、直接丟逾時。
   沒過就把這次請求的 connect、read、write、pool 逾時都壓到剩餘時間以內
3. **超載不重試**：429、503 的回應加 `x-should-retry: false`，openai SDK 看到就不重試。
   SDK 預設會重試這兩個狀態碼，不關的話超載時排隊只會更長，而且沒有任何錯誤訊息。
   閘道的設定錯（503 `no backends available`）與閘道逾時（504 `request timeout`）不管
   `retry_overloaded` 都標不重試：要讀 body 才分得出來，所以鉤子對那幾個狀態碼先把 body
   讀進來（錯誤回應本來就會被 SDK 讀完）。閘道逾時再送一次只會再等一個時限、GPU 再多跑一份
4. **非同步呼叫的總時間**：`ainvoke`、`astream` 用 `asyncio.timeout` 包住，到時取消
   進行中的請求；取消會關掉那條連線，閘道靠連線關閉通知 GPU 停。逐段逾時（第 2 點）
   只限每一段讀寫，串流時每段都沒超過、總時間卻可能超過，所以要另外包
5. **錯誤類**：丟出前換成 `InferenceMisconfigured`、`InferenceOverloaded`、`InferenceTimeout`、
   `InferenceModelError`；串流在開始前收到錯誤回應也走同一條

同步呼叫（`invoke`、`stream`）只有第 2 點的逐段逾時，加上串流時每段之間檢查時限：同步
路徑無法從外面取消一個阻塞中的讀取，單一段讀取最多等到送出時剩下的秒數。要嚴格的上限
就用非同步呼叫。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any

import openai
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI

from dev.contracts.inference import PRIORITY_HEADER, InferenceTimeout, current_call_policy
from dev.infra.llm_errors import (
    GATEWAY_TEXT_STATUSES,
    OVERLOAD_STATUSES,
    gateway_misconfig_detail,
    is_gateway_timeout,
    to_inference_error,
)

_TIMEOUT_KEYS = ("connect", "read", "write", "pool")


class DeadlinePassed(openai.APITimeoutError):
    """送出前發現時限已過。是 `OpenAIError` 的子類：SDK 遇到它原樣往外丟，不重試、不包裝。"""


def _prepare(request: Any) -> None:
    policy = current_call_policy()
    if policy.priority is not None:
        request.headers[PRIORITY_HEADER] = policy.priority.value
    remaining = policy.remaining()
    if remaining is None:
        return
    if remaining <= 0:
        raise DeadlinePassed(request=request)
    current = request.extensions.get("timeout") or {}
    request.extensions["timeout"] = {
        key: remaining if current.get(key) is None else min(current[key], remaining) for key in _TIMEOUT_KEYS
    }


def _mark_no_retry(response: Any) -> None:
    if response.status_code in OVERLOAD_STATUSES:
        response.headers["x-should-retry"] = "false"


def _needs_body(response: Any) -> bool:
    return response.status_code in GATEWAY_TEXT_STATUSES and response.headers.get("x-should-retry") != "false"


def _mark_gateway_text(response: Any) -> None:
    """閘道的設定錯與逾時：重送不會好，標不重試。"""
    status, text = response.status_code, response.text
    if gateway_misconfig_detail(status, text) is not None or is_gateway_timeout(status, text):
        response.headers["x-should-retry"] = "false"


def _mark_gateway_text_sync(response: Any) -> None:
    if _needs_body(response):
        response.read()
        _mark_gateway_text(response)


def build_http_clients(*, retry_overloaded: bool = False, proxy: str | None = None) -> tuple[Any, Any]:
    """回傳 `(同步, 非同步)` 兩個 http client，給 `ChatOpenAI(http_client=, http_async_client=)`。

    用 openai 自己的預設 client（同樣的連線上限與轉址設定），只多掛事件鉤子。
    `retry_overloaded=True` 時不標 `x-should-retry`，429、503 交回 SDK 照 `max_retries` 重試；
    閘道的設定錯與逾時照樣標不重試。
    `proxy`：給了就兩個 client 都經這個代理。
    """

    async def on_request(request: Any) -> None:
        _prepare(request)

    async def on_response(response: Any) -> None:
        _mark_no_retry(response)

    async def on_response_gateway_text(response: Any) -> None:
        if _needs_body(response):
            await response.aread()
            _mark_gateway_text(response)

    sync_hooks: dict[str, list[Any]] = {"request": [_prepare], "response": []}
    async_hooks: dict[str, list[Any]] = {"request": [on_request], "response": []}
    if not retry_overloaded:
        sync_hooks["response"].append(_mark_no_retry)
        async_hooks["response"].append(on_response)
    # 排在後面：已標不重試的就不必讀 body
    sync_hooks["response"].append(_mark_gateway_text_sync)
    async_hooks["response"].append(on_response_gateway_text)
    extra: dict[str, Any] = {"proxy": proxy} if proxy else {}
    return (
        openai.DefaultHttpxClient(event_hooks=sync_hooks, **extra),
        openai.DefaultAsyncHttpxClient(event_hooks=async_hooks, **extra),
    )


def default_proxy() -> str | None:
    """`ChatOpenAI` 本來會用的代理（langchain-openai 從 `OPENAI_PROXY` 讀）。

    自帶 http client 時 `ChatOpenAI` 不收 `openai_proxy`（同時給會建構失敗），所以先取出來
    交給 `build_http_clients()`，代理設定照舊生效。值由 langchain-openai 的欄位預設決定，kit 不自己讀環境變數。
    """
    factory = ChatOpenAI.model_fields["openai_proxy"].default_factory
    value = factory() if factory is not None else None  # type: ignore[call-arg]
    return value or None


def _raise_translated(exc: Exception) -> None:
    """換得成 kit 錯誤類就丟換好的（原例外接在 `__cause__`）；換不了或已經是就什麼都不做，呼叫端接著 `raise`。"""
    new = to_inference_error(exc)
    if new is not None and new is not exc:
        raise new from exc


def _timeout() -> InferenceTimeout:
    return InferenceTimeout("模型呼叫超過時限，已中止並關閉連線")


class PolicyChatOpenAI(ChatOpenAI):
    """`ChatOpenAI` 加上非同步呼叫的總時限與錯誤類翻譯。header 與逐段逾時在 http client 的鉤子。"""

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        try:
            return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as exc:
            _raise_translated(exc)
            raise

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        policy = current_call_policy()
        try:
            for chunk in super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs):
                # 同步路徑取消不了阻塞中的讀取，至少每段之間檢查：上游一直有細流進來也停得下
                remaining = policy.remaining()
                if remaining is not None and remaining <= 0:
                    raise _timeout()
                yield chunk
        except Exception as exc:
            _raise_translated(exc)
            raise

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        remaining = current_call_policy().remaining()
        try:
            if remaining is None:
                return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)
            if remaining <= 0:
                raise _timeout()
            async with asyncio.timeout(remaining) as scope:
                return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except TimeoutError as exc:
            if remaining is not None and scope.expired():
                raise _timeout() from exc
            raise
        except Exception as exc:
            _raise_translated(exc)
            raise

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        policy = current_call_policy()
        inner = super()._astream(messages, stop=stop, run_manager=run_manager, **kwargs)
        try:
            while True:
                remaining = policy.remaining()
                try:
                    if remaining is None:
                        chunk = await anext(inner)
                    else:
                        if remaining <= 0:
                            raise _timeout()
                        # 只包「取下一段」：yield 不能放在 timeout 範圍裡，否則逾時會取消到呼叫端
                        async with asyncio.timeout(remaining) as scope:
                            chunk = await anext(inner)
                except StopAsyncIteration:
                    return
                except TimeoutError as exc:
                    if remaining is not None and scope.expired():
                        raise _timeout() from exc
                    raise
                except Exception as exc:
                    _raise_translated(exc)
                    raise
                yield chunk
        finally:
            await inner.aclose()  # type: ignore[attr-defined]
