"""LLM 建構：`LlmSpec`（要什麼樣的 LLM）與 `build_llm()`（把它造出來）。

這個模組只負責「照 spec 造 LLM」，完全不知道設定從哪來。讀設定、決定各角色用
什麼模型、要不要快取，是組裝根的事（可用 `dev.infra.llm_factory.LlmRoles`）。

刻意沒有的東西：

- **fallback 鏈**：「先試 A、失敗再退 B」需要的時候由呼叫端自己組，這裡不先造一個
  描述不存在行為的介面，免得讓人以為系統有失敗退避。
- **singleton**：`build_llm()` 是純函式，每次呼叫都造新的；同一個行程裡兩組設定
  因此互不干擾。
"""
from __future__ import annotations

from pydantic import SecretStr

from dataclasses import dataclass
from enum import Enum

from langchain_core.language_models.chat_models import BaseChatModel


class LlmProvider(str, Enum):
    """支援的 provider。

    用 enum 而不是裸字串：這是共用層的公開契約，打錯字應該當場報錯，而不是拖到
    `build_llm()` 才發現「不認識的 provider」——或更糟，靜默走進某個預設分支。
    繼承 `str` 讓它在 log / 稽核輸出裡仍然是可讀的字串。

    要加新 provider：在這裡加一個成員，並在 `build_llm()` 的分派加一支。兩處都改
    不了的話 `build_llm()` 會 raise，不會有「enum 有但建不出來」的半套狀態。
    """

    OPENAI_COMPATIBLE = "openai_compatible"   # ChatOpenAI（含各家 OpenAI 相容端點）
    GOOGLE_GENAI = "google_genai"             # ChatGoogleGenerativeAI


@dataclass(frozen=True)
class LlmSpec:
    """一個 LLM 的完整建構規格。

    frozen：spec 是「要什麼」的描述，建好之後不該被改。要不同的就再造一個——這讓它
    可以安全地被共用、被放進 dict 當 key、被記進稽核文件。

    值域檢查在 `__post_init__` 做：設定錯誤在**建構期**失敗，而不是等到第一次呼叫 LLM 才收到一個難解讀的 API 錯誤。
    空的 api_key 尤其值得擋——那通常代表環境變數沒設，而它的症狀（401）離原因很遠。
    """

    provider: LlmProvider
    model: str
    api_key: str
    api_base: str | None = None
    temperature: float = 0.3
    timeout: int = 60
    streaming: bool = False
    # None＝各 provider 的預設：OPENAI_COMPATIBLE 為 1，GOOGLE_GENAI 不傳、用套件預設
    max_retries: int | None = None
    # 429、503 要不要交給 SDK 照 max_retries 重試。預設不要：超載時重試只會把排隊拉更長。
    # 只對 OPENAI_COMPATIBLE 有作用
    retry_overloaded: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.provider, LlmProvider):
            raise ValueError(
                f"provider 必須是 LlmProvider，收到 {type(self.provider).__name__}："
                f"{self.provider!r}"
            )
        if not self.model:
            raise ValueError("model 不可為空")
        if not self.api_key:
            raise ValueError(
                f"api_key 不可為空（model={self.model!r}）—— 通常代表環境變數沒設；"
                "讓它在這裡炸，比等到呼叫 API 收到 401 好追"
            )
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError(
                f"temperature 必須介於 0.0 與 2.0 之間（含），收到 {self.temperature!r}"
            )
        if self.timeout <= 0:
            raise ValueError(f"timeout 必須為正數（秒），收到 {self.timeout!r}")
        if self.max_retries is not None and self.max_retries < 0:
            raise ValueError(f"max_retries 不可為負數，收到 {self.max_retries!r}")


def build_llm(spec: LlmSpec) -> BaseChatModel:
    """照 spec 造出 LLM 實例。純函式，不快取、不讀任何設定。

    OPENAI_COMPATIBLE 造的是 `PolicyChatOpenAI`（`ChatOpenAI` 的子類）：讀
    `dev.contracts.inference` 的優先序與時限宣告、429/503 預設不重試、錯誤換成 kit 的錯誤類，
    見 `dev.infra.llm_policy`。GOOGLE_GENAI 沒有這些。

    不認識的 provider 直接 raise，不留「預設走某一支」的後門——那種後門會讓一個打錯
    的 provider 悄悄拿到錯的模型。
    """
    if spec.provider is LlmProvider.OPENAI_COMPATIBLE:
        from dev.infra.llm_policy import PolicyChatOpenAI, build_http_clients, default_proxy

        http_client, http_async_client = build_http_clients(
            retry_overloaded=spec.retry_overloaded, proxy=default_proxy()
        )
        return PolicyChatOpenAI(
            model=spec.model,
            api_key=SecretStr(spec.api_key),   # 欄位別名；與 openai_api_key= 等價，型別宣告只認別名
            base_url=spec.api_base,
            temperature=spec.temperature,
            timeout=spec.timeout,
            max_retries=1 if spec.max_retries is None else spec.max_retries,
            streaming=spec.streaming,
            http_client=http_client,
            http_async_client=http_async_client,
            openai_proxy=None,  # 代理已交給上面的 client
        )

    if spec.provider is LlmProvider.GOOGLE_GENAI:
        from langchain_google_genai import ChatGoogleGenerativeAI

        # 這個 provider 沒有 api_base / streaming 的對應參數，spec 給了也不會用到。
        extra = {} if spec.max_retries is None else {"max_retries": spec.max_retries}
        return ChatGoogleGenerativeAI(
            model=spec.model,
            google_api_key=spec.api_key,
            temperature=spec.temperature,
            timeout=spec.timeout,
            **extra,
        )

    raise ValueError(f"不支援的 provider：{spec.provider!r}（見 LlmProvider 與本函式的分派）")
