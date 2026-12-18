"""業務設定：各部分用哪個實作、設定值多少。項目只寫這一份，結構不動。

    config = DocflowConfig(
        loader=MyLoader(), redactor=MyRedactor(),
        summarizer=LlmSummarizer(model), combiner=TreeCombiner(model),
        extractor=LlmExtractor(model), schema=(FieldSpec("topic", "討論主題"),),
        judge=StepJudge(judge_model), rubric=(RubricItem("grounded", "每句都有原文依據"),),
        reviser=LlmReviser(model), max_revisions=1,
    )

`redactor` 沒給，建圖時就 raise：沒有遮蔽就不准呼叫模型。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from dev.docflow.defaults import DefaultAggregator, DefaultGrouper, NoExamples
from dev.docflow.parts import (
    Aggregator,
    Combiner,
    ExampleSelector,
    Extractor,
    FieldSpec,
    Grouper,
    Judge,
    Loader,
    Redactor,
    ReferenceCheck,
    Reviser,
    RubricItem,
    RuleCheck,
    Summarizer,
)
from dev.prompts import Prompt

MAX_REVISIONS_LIMIT = 2


@dataclass(frozen=True)
class DocflowConfig:
    """一個業務類型的設定。

    - `max_revisions`：改寫輪數上限，0 到 2
    - `combine_budget`：一次合併呼叫可放的字元數
    - `judge_source_budget`：送給評審的原文字元數上限
    - `examples_k`：每個集合挑幾個範例
    - `eval_mode`：評估模式，選範例一律排除本集合；外層實驗圖強制打開
    - `max_state_chars`：state 裡任何一個字串的長度上限，超過就 raise（防全文進 state）
    - `step_versions`：`{部分名: 版本字串}`，改了提示詞或實作邏輯時調，冪等鍵跟著變
    """

    loader: Loader
    redactor: Redactor | None
    summarizer: Summarizer
    combiner: Combiner
    extractor: Extractor
    summarize_prompt: Prompt | None = None
    grouper: Grouper = field(default_factory=DefaultGrouper)
    example_selector: ExampleSelector = field(default_factory=NoExamples)
    schema: tuple[FieldSpec, ...] = ()
    rule_checks: tuple[RuleCheck, ...] = ()
    judge: Judge | None = None
    rubric: tuple[RubricItem, ...] = ()
    aggregator: Aggregator | None = None
    reviser: Reviser | None = None
    reference_check: ReferenceCheck | None = None
    max_revisions: int = 1
    combine_budget: int = 12_000
    judge_source_budget: int = 20_000
    examples_k: int = 0
    eval_mode: bool = False
    max_state_chars: int = 512
    step_versions: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0 <= self.max_revisions <= MAX_REVISIONS_LIMIT:
            raise ValueError(f"max_revisions 要在 0 到 {MAX_REVISIONS_LIMIT}，收到 {self.max_revisions}")
        if self.max_revisions > 0 and self.reviser is None:
            raise ValueError("max_revisions 大於 0 要給 reviser")
        if self.rubric and self.judge is None:
            raise ValueError("有 rubric 要給 judge")

    def resolved_aggregator(self) -> Aggregator:
        return self.aggregator or DefaultAggregator(self.max_revisions)

    def step_version(self, part: str, *extra: Any) -> str:
        """冪等鍵的 step_version：部分的版本字串、實作類別名、設定值。"""
        impl = {"summarize": self.summarizer, "combine": self.combiner, "extract": self.extractor}.get(part)
        settings = getattr(impl, "settings", None)  # 動態取值：實作可選擇揭露設定值
        return "|".join(str(x) for x in (
            self.step_versions.get(part, "1"), type(impl).__name__ if impl else "",
            settings() if callable(settings) else "", *extra))

    @property
    def schema_names(self) -> Sequence[str]:
        return [f.name for f in self.schema]
