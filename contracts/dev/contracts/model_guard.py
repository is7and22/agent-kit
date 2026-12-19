"""模型呼叫護欄的介面：遮罩器、輸出檢查、兩種錯誤，以及「這個模型物件有沒有帶護欄」的標記。

包覆層的實作在 `dev.infra.llm_guard.ModelGuard`。介面放這裡，是因為節點要接得到錯誤類、
`dev.graphdoc` 要認得標記，而兩者都不依賴 `dev.infra`。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from langchain_core.messages import AIMessage

#: 包覆層放在模型物件、`LlmRoles` 放在自己身上的屬性，值是掛了哪幾樣
GUARD_ATTR = "__model_guard__"
MASKING = "個資遮罩"
OUTPUT_CHECK = "輸出檢查"


@dataclass(frozen=True)
class Masked:
    """遮好的文字與對照表 `{文字裡的代號: 原值}`。

    代號在一次 `mask()` 的結果裡不重複、也不是原文本來就有的字串即可，包覆層會換成跨訊息一致的代號。代號裡的英文字
    （例 `<PERSON_1>` 的 `PERSON`）會留給模型看，讓它知道那是哪一類。
    """

    text: str
    codes: Mapping[str, str]


class Masker(Protocol):
    """把一段文字裡的個資換成代號。要遮哪些類別、怎麼辨識由項目決定。

    非同步的模型呼叫會在執行緒裡呼叫它，所以可以做同步的網路呼叫，但要能同時被多個執行緒用。
    辨識不了（例：服務連不上）就丟例外，不要回傳原文：包覆層看到例外就不送出。
    """

    def mask(self, text: str) -> Masked: ...


@dataclass(frozen=True)
class OutputIssue:
    """輸出檢查的結論。`rule` 會進錯誤訊息或回應的 metadata，不要放模型的原文。"""

    rule: str
    reject: bool = True


class OutputCheck(Protocol):
    """模型回來後、交給節點前跑。沒問題回 `None`。看到的是還原前的回應，個資仍是代號。

    非同步的模型呼叫會在執行緒裡呼叫它。
    """

    def __call__(self, message: AIMessage) -> OutputIssue | None: ...


class MaskingFailed(RuntimeError):
    """遮罩沒做成。模型沒有被呼叫，原文沒有送出。"""


class OutputRejected(RuntimeError):
    """輸出檢查拒絕了模型的回應，節點拿不到它。"""

    def __init__(self, rule: str) -> None:
        super().__init__(f"模型的回應被輸出檢查拒絕：{rule}")
        self.rule = rule


def guard_parts(model: object) -> tuple[str, ...]:
    """這個模型物件的護欄掛了哪幾樣。沒帶護欄回空 tuple。"""
    return tuple(getattr(model, GUARD_ATTR, ()))  # 動態取值：只有包過的類別有
