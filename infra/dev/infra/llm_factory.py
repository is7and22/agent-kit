"""LLM 接線的兩個小工具：閘道改寫與依角色快取。

`build_llm()` 是純函式；這裡放的是組裝根常寫、又跟項目無關的那一層：

- `via_gateway()`：有 LLM 閘道時，把 spec 改指向閘道的角色別名。
- `LlmRoles`：角色名 → spec，第一次取用時才建、建好後快取。

設定從哪來（環境變數、設定檔）仍是呼叫端的事，本模組不讀任何設定。

    roles = LlmRoles({
        "agent": via_gateway(LlmSpec(...), gateway=gw, alias="agent-chat"),
        "classifier": LlmSpec(...),
    })
    router = IntentRouter(..., intent_classifier=LLMIntentClassifier(llm=roles.get("classifier")))
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace

from langchain_core.language_models.chat_models import BaseChatModel

from dev.contracts.model_guard import GUARD_ATTR
from dev.infra.llm_guard import ModelGuard
from dev.infra.llm_spec import LlmProvider, LlmSpec, build_llm


@dataclass(frozen=True)
class LlmGateway:
    """OpenAI 相容的 LLM 閘道。`url` 空字串代表不走閘道。"""

    url: str
    api_key: str


def via_gateway(direct: LlmSpec, *, gateway: LlmGateway | None, alias: str) -> LlmSpec:
    """閘道開著就把 spec 改指向閘道的 `alias`，否則原樣回傳 `direct`。

    只換「送去哪裡、哪個模型、哪把金鑰」；temperature、timeout、streaming 是角色的
    性質，跟送去哪裡無關，不動。

    `max_retries=1` 而不是 0：閘道的重試只看得到上游回的狀態碼，上游無聲掛住時
    沒有狀態碼可比，閘道接不住；所以由 agent 這一層負責一次重試。重試只放一層，
    多層是相乘不是相加。
    """
    if gateway is None or not gateway.url:
        return direct
    if not alias:
        raise ValueError("走閘道時 alias 不可為空")
    return replace(
        direct,
        provider=LlmProvider.OPENAI_COMPATIBLE,
        model=alias,
        api_key=gateway.api_key,
        api_base=gateway.url,
        max_retries=1,
    )


class LlmRoles:
    """角色名 → LLM。第一次取用時才建，之後回同一個實例。

    spec 在建構時就交進來，所以缺金鑰這類錯誤在建 `LlmSpec` 時就失敗，不必等到
    第一次呼叫。快取是這個物件自己的，不是模組級全域：同一個行程可以有兩組。

    給了 `guard` 就每個角色的模型物件都帶護欄（個資遮罩、輸出檢查），見 `dev.infra.llm_guard`。
    """

    def __init__(self, specs: Mapping[str, LlmSpec], *, guard: ModelGuard | None = None) -> None:
        if not specs:
            raise ValueError("LlmRoles 至少要一個角色")
        self._specs = dict(specs)
        self._guard = guard
        # 節點拿著整組角色、呼叫時才取模型時，graphdoc 看這個屬性
        setattr(self, GUARD_ATTR, guard.parts if guard is not None else ())  # 動態設值：屬性名由 contracts 定
        self._built: dict[str, BaseChatModel] = {}
        self._lock = threading.Lock()

    def roles(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def spec(self, role: str) -> LlmSpec:
        try:
            return self._specs[role]
        except KeyError as e:
            raise KeyError(f"沒有這個 LLM 角色：{role!r}（已定義：{sorted(self._specs)}）") from e

    def get(self, role: str) -> BaseChatModel:
        spec = self.spec(role)
        with self._lock:
            llm = self._built.get(role)
            if llm is None:
                llm = build_llm(spec)
                if self._guard is not None:
                    llm = self._guard.wrap(llm)
                self._built[role] = llm
            return llm
