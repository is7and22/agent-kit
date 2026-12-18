"""12 個可替換部分的介面。業務換的是實作，不是節點：每個部分在圖上固定是一個節點。

| 部分 | 介面 | 圖上的節點 |
|---|---|---|
| 載入 | `Loader.load(source) -> Collection` | `load` |
| 遮蔽 | `Redactor.redact(item) -> Item` | `redact` |
| 分組 | `Grouper.group(items) -> list[Group]` | `group` |
| 選範例 | `ExampleSelector.select(collection, k, exclude) -> list[Example]` | `select_examples` |
| 摘要 | `Summarizer.run(group, items, prompt, examples) -> Output` | `summarize`（每組一個 `Send`） |
| 合併 | `Combiner.run(outputs, budget) -> Output` | `combine` |
| 抽取 | `Extractor.run(text, schema, sources) -> Extraction` | `extract` |
| 規則檢查 | `RuleCheck.check(output) -> CheckResult` | `rule_check` |
| 模型評審 | `Judge.judge(output, source, rubric) -> list[CheckResult]` | `judge` |
| 彙總 | `Aggregator.decide(results, round) -> Verdict` | `aggregate` |
| 改寫 | `Reviser.run(output, failed) -> Output` | `revise` |
| 實驗 | `ReferenceCheck.compare(result, output, expected) -> list[CheckResult]` | 外層圖的 `experiment` |

分組的設定值（每段上限、門檻）是實作的建構參數，不另外傳 `cfg`。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig

from dev.docflow.model import (
    CheckResult,
    Collection,
    Evidence,
    Example,
    Group,
    Item,
    Output,
    Result,
    Review,
    Verdict,
)
from dev.prompts import Prompt


class Part(StrEnum):
    """12 個部分。節點的 `semantic_tag` 是 `docflow.<值>`。"""

    LOAD = "load"
    REDACT = "redact"
    GROUP = "group"
    SELECT_EXAMPLES = "select_examples"
    SUMMARIZE = "summarize"
    COMBINE = "combine"
    EXTRACT = "extract"
    RULE_CHECK = "rule_check"
    JUDGE = "judge"
    AGGREGATE = "aggregate"
    REVISE = "revise"
    EXPERIMENT = "experiment"

    @property
    def tag(self) -> str:
        return f"docflow.{self.value}"


@runtime_checkable
class ChatModel(Protocol):
    """模型只要有 LangChain 的 `ainvoke`。回應的 `.content` 經 `dev.contracts.extract_text` 轉字串。"""

    async def ainvoke(self, input: Sequence[BaseMessage], config: RunnableConfig | None = None) -> BaseMessage: ...


class Loader(Protocol):
    """`source` 是短字串（集合 id 或路徑）：它會進 state 與背景工作的參數。

    同步介面；節點用 `asyncio.to_thread` 呼叫，讀檔或查資料庫不會卡住事件迴圈。
    """

    def load(self, source: str) -> Collection: ...


class Redactor(Protocol):
    """回傳遮蔽後的項目。丟例外或回空字串，整個集合停下並標 fail，不會送原文。"""

    def redact(self, item: Item) -> Item: ...


class Grouper(Protocol):
    def group(self, items: Sequence[Item]) -> list[Group]: ...


class ExampleSelector(Protocol):
    """`exclude` 是不得選的集合 id。評估模式下節點一律把本集合加進去，選回來後再濾一次。

    `collection` 的 `items` 是遮蔽後的項目（略過的不在內），`attachments` 是空的：實作拿它算向量
    或查詢時不會送出原文。
    """

    def select(self, collection: Collection, k: int, exclude: frozenset[str]) -> list[Example]: ...


class Summarizer(Protocol):
    """`items` 是這一組遮蔽後的項目，依 seq 排序。"""

    async def run(self, group: Group, items: Sequence[Item], prompt: Prompt,
                  examples: Sequence[Example]) -> Output: ...


@dataclass(frozen=True)
class CombineContext:
    """合併時可參考的集合資訊。`item_count` 是載入的件數（遮蔽時略過的不扣）；
    `group_labels` 依組的順序，與 `outputs` 一一對應。"""

    item_count: int
    group_labels: tuple[str, ...]


class Combiner(Protocol):
    """`budget` 是一次模型呼叫可放的字元數。

    實作的 `run` 有名為 `context` 的參數時，節點另外傳 `context=CombineContext(...)`；
    沒有就照舊只傳兩個參數，既有實作不必改。
    """

    async def run(self, outputs: Sequence[Output], budget: int) -> Output: ...


@dataclass(frozen=True)
class FieldSpec:
    """要抽的一個欄位。"""

    name: str
    description: str


@dataclass(frozen=True)
class Extraction:
    """抽取結果。引文對不回原文的值是 None，`evidence` 沒有那個欄位。

    `error` 非空表示整個回應沒抽成（例如解析不了），跟「模型說沒有這個值」分開：
    圖會記一條阻擋的檢查 `docflow.extract_parsed`，這次的產出不記冪等鍵。
    """

    fields: Mapping[str, Any]
    evidence: Mapping[str, tuple[Evidence, ...]] = field(default_factory=dict)
    error: str = ""


class Extractor(Protocol):
    """`sources` 是 `{item_id: 遮蔽後原文}`，引文驗證用。

    實作的 `run` 有名為 `combined` 的參數時，節點另外傳 `combined=<合併產出的 Output>`
    （拿得到合併時給的 `fields`）；沒有就照舊只傳三個參數。存檔的欄位一律是回傳的 `Extraction.fields`。
    """

    async def run(self, text: str, schema: Sequence[FieldSpec],
                  sources: Mapping[str, str]) -> Extraction: ...


class RuleCheck(Protocol):
    def check(self, output: Output) -> CheckResult: ...


@dataclass(frozen=True)
class RubricItem:
    """評審的一項。`blocking=False` 只警告。"""

    id: str
    question: str
    blocking: bool = True


class Judge(Protocol):
    """`source` 是遮蔽後的原文（依預算截斷）。"""

    async def judge(self, output: Output, source: str,
                    rubric: Sequence[RubricItem]) -> list[CheckResult]: ...


class Aggregator(Protocol):
    """`round` 從 0 起算：第 0 輪審的是沒改寫過的版本。"""

    def decide(self, results: Sequence[CheckResult], round: int) -> Verdict: ...


class Reviser(Protocol):
    """`failed` 只有不合格的項目（含證據）。回傳的新版要帶 `round`。"""

    async def run(self, output: Output, failed: Sequence[CheckResult]) -> Output: ...


class Finalizer(Protocol):
    """產出節點選定版本後再處理一次（例：強制替換某些詞）。`review` 是選定的那一輪審稿紀錄。

    回傳的產出經 `DocflowConfig.gates_after_finalize` 再檢查一次，有阻擋項不過就標 fail。不是 12 個部分之一，
    沒設就不在圖上。
    """

    async def run(self, output: Output, review: Review) -> Output: ...


class ReferenceCheck(Protocol):
    """實驗：拿一個集合的結果對參考答案逐項判定。失敗的集合 `output` 是 None。"""

    def compare(self, result: Result, output: Output | None,
                expected: Mapping[str, Any]) -> list[CheckResult]: ...
