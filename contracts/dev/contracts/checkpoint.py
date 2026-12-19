"""12 面向設計檢查點：用 `@implements` 宣告一段程式碼扮演哪個面向。

三條規則：

1. 一個檢查點分兩欄判。「有沒有做」由 `dev.graphdoc` 從程式結構推（型別、注入與接線），
   「做對沒有」由測試與評估的執行結果印證。有接上不等於做對。
2. marker 是宣告，貼在做那件事的程式碼上。結構推得出來時以結構為準，拿掉 marker 判定不變；
   推不出來才看 marker，而且標成「宣告，未由結構保證」，不當成有接上。
3. 結構推不出、也沒有 marker 的檢查點照樣列出來，標「未宣告」，不猜理由。目的是讓沒處理到的
   需求不會在人看不見的地方消失：marker 若由 AI 生成，它忘掉的需求也不會有 marker。

`implements()` 可以一次宣告多個 checkpoint，也可以疊多層裝飾器，效果相同，都是
往 `__checkpoints__` 這個 list 屬性累加。

## 實體抽取（ENTITY_EXTRACTION）的定義

節點作為黑箱，把自由文本轉成定義好的結構化資料，供後續流程使用。實作手段
（LLM、規則、查表）不在定義內：解析節點哪天從 LLM 換成規則式，節點的角色沒變，
marker 不該因此變假。

與意圖識別的分界：意圖是「使用者想做什麼」，用於路由；實體是資料，用於後續參數。
只把 state 裡已抽好的值組成 payload 呼叫寫入 tool 的節點不算實體抽取，只標
`TOOL_CALLING`。

### `extracts=` 參數

```python
@implements(Checkpoint.ENTITY_EXTRACTION, Checkpoint.TOOL_CALLING,
            extracts=("form_slots",))
async def understand_turn_node(state: ChatState, config): ...
```

`extracts` 指名這個節點負責產出 state 裡的哪幾個欄位。這是引用既有的 State
TypedDict，不是重新定義語意；名字可以機械驗證存在性，自由文字標籤不行。
`extracts` 刻意是子集：路由用的控制欄位不算實體，哪幾個算由作者判斷。

驗證在裝飾當下（模組載入期）就做：`extracts` 裡每個名字都必須是節點 `state`
參數型別的欄位，否則 `ValueError`；`extracts` 也只在同時宣告
`Checkpoint.ENTITY_EXTRACTION` 時合法。
"""
from __future__ import annotations

import typing
from enum import Enum


class Checkpoint(Enum):
    """12 面向設計檢查點。長期記憶編為 5b，附在短期記憶之後。

    成員清單只寫在這裡，`CHECKPOINT_IDS` 由它導出。反過來用 `Enum(...)` 動態建的話，
    型別檢查器看不到成員。
    """
    INTENT_RECOGNITION = "intent_recognition"
    ENTITY_EXTRACTION = "entity_extraction"
    TOOL_CALLING = "tool_calling"
    STATE_MANAGEMENT = "state_management"
    SHORT_TERM_MEMORY = "short_term_memory"
    LONG_TERM_MEMORY = "long_term_memory"
    PLANNING = "planning"
    HUMAN_IN_THE_LOOP = "human_in_the_loop"
    GUARDRAILS = "guardrails"
    CONFIDENCE_SCORE = "confidence_score"
    OBSERVABILITY = "observability"
    EVALUATION = "evaluation"
    HALLUCINATION = "hallucination"


CHECKPOINT_IDS: tuple[str, ...] = tuple(cp.value for cp in Checkpoint)

# (顯示編號, 中文名稱)，與 CHECKPOINT_IDS 一一對應。是固定術語，所有 agent 共用。
CHECKPOINT_LABELS: dict[str, tuple[str, str]] = {
    "intent_recognition": ("1", "意圖識別"),
    "entity_extraction": ("2", "實體抽取"),
    "tool_calling": ("3", "工具呼叫"),
    "state_management": ("4", "狀態管理"),
    "short_term_memory": ("5", "短期記憶"),
    "long_term_memory": ("5b", "長期記憶"),
    "planning": ("6", "規劃"),
    "human_in_the_loop": ("7", "人機協作"),
    "guardrails": ("8", "護欄"),
    "confidence_score": ("9", "信心分數／轉真人"),
    "observability": ("10", "可觀測性"),
    "evaluation": ("11", "評估"),
    "hallucination": ("12", "幻覺"),
}



def implements(*checkpoints: Checkpoint, extracts: tuple[str, ...] = ()):
    """宣告這段程式碼（節點函式、method、class）扮演哪些檢查點面向。

    把傳入的 `Checkpoint` 累加進 `__checkpoints__`，不改變被裝飾對象的行為。
    「這裡負責什麼」由這個裝飾器回答，「做得對不對」是別的驗證程式的職責。

    `extracts`：只在宣告 `Checkpoint.ENTITY_EXTRACTION` 時允許，指名這個節點負責
    產出 state 的哪幾個欄位，見模組 docstring。名字在裝飾當下核對，不存在就 raise。
    """
    if extracts and Checkpoint.ENTITY_EXTRACTION not in checkpoints:
        raise ValueError(
            "implements(extracts=...)：extracts 只在同時宣告 "
            "Checkpoint.ENTITY_EXTRACTION 時合法"
        )

    def decorator(fn_or_cls):
        if extracts:
            hints = typing.get_type_hints(fn_or_cls)
            state_cls = hints.get("state")
            if state_cls is None:
                raise ValueError(
                    f"{getattr(fn_or_cls, '__qualname__', fn_or_cls)}：帶 extracts 的節點"  # 動態取值：任意可呼叫物件不一定有這個 dunder，只用於訊息與識別
                    "函式必須有型別標注的 `state` 參數，才能核對欄位是否存在"
                )
            known_fields = set(typing.get_type_hints(state_cls).keys())
            unknown = [f for f in extracts if f not in known_fields]
            if unknown:
                raise ValueError(
                    f"{fn_or_cls.__qualname__}：extracts={unknown} 不是 "
                    f"{state_cls.__name__} 的欄位"
                )
            fn_or_cls.__checkpoint_extracts__ = [
                *getattr(fn_or_cls, "__checkpoint_extracts__", []), *extracts,  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
            ]
        fn_or_cls.__checkpoints__ = [*getattr(fn_or_cls, "__checkpoints__", []), *checkpoints]  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
        return fn_or_cls
    return decorator
