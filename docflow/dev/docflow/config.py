"""業務設定：各部分用哪個實作、設定值多少。項目只寫這一份，結構不動。

    config = DocflowConfig(
        loader=MyLoader(), redactor=MyRedactor(),
        summarizer=LlmSummarizer(model), combiner=TreeCombiner(model),
        extractor=LlmExtractor(model), schema=(FieldSpec("topic", "討論主題"),),
        judge=StepJudge(judge_model), rubric=(RubricItem("grounded", "每句都有原文依據"),),
        reviser=LlmReviser(model), max_revisions=1,
    )

`redactor` 沒給，建圖時就 raise：沒有遮蔽就不准呼叫模型。

四個路由設定點（`redact_retries`／`on_empty_item`、`empty_output`、`gates_after_*`、`select_review`／`finalize`）
預設值等於沒有這些設定時的行為；有設定的才在圖上加節點，見 `dev.docflow.graph`。
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from dev.docflow.defaults import DefaultAggregator, DefaultGrouper, NoExamples
from dev.docflow.model import Collection, Output, Review
from dev.docflow.parts import (
    Aggregator,
    Combiner,
    ExampleSelector,
    Extractor,
    FieldSpec,
    Finalizer,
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

    路由設定點（預設值都等於沒設）：

    - `redact_retries`：遮蔽每件丟例外時再試幾次，用完才整個集合 fail
    - `on_empty_item`：某一件遮蔽回空字串時，`"fail"` 整個集合 fail；`"skip"` 略過那一件，
      id 與原因記進 `Result.skipped`，其他件照跑
    - `empty_output`：沒有任何組（含全部被略過）時產出的固定內容，收遮蔽後的集合；不呼叫模型，
      判定 PASS。沒給就標 fail
    - `gates_after_combine`、`gates_after_revise`：合併、改寫的產出先過這些檢查（關卡），任一
      阻擋項不過就 fail，不進抽取與評審
    - `gates_after_finalize`：`finalize` 處理後的產出再過這些檢查，不過就 fail；要給 `finalize`
    - `select_review`：產出節點從每輪審稿紀錄裡挑哪一版；沒給用「通過的裡挑，否則全部裡挑
      `(score, round)` 最大」
    - `finalize`：挑定版本後再處理一次，結果經 `gates_after_finalize`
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
    redact_retries: int = 0
    on_empty_item: Literal["fail", "skip"] = "fail"
    empty_output: Callable[[Collection], Output] | None = None
    gates_after_combine: tuple[RuleCheck, ...] = ()
    gates_after_revise: tuple[RuleCheck, ...] = ()
    gates_after_finalize: tuple[RuleCheck, ...] = ()
    select_review: Callable[[Sequence[Review]], Review] | None = None
    finalize: Finalizer | None = None

    def __post_init__(self) -> None:
        if self.redact_retries < 0:
            raise ValueError(f"redact_retries 不能小於 0，收到 {self.redact_retries}")
        if self.on_empty_item not in ("fail", "skip"):
            raise ValueError(f"on_empty_item 只能是 fail 或 skip，收到 {self.on_empty_item!r}")
        if not 0 <= self.max_revisions <= MAX_REVISIONS_LIMIT:
            raise ValueError(f"max_revisions 要在 0 到 {MAX_REVISIONS_LIMIT}，收到 {self.max_revisions}")
        if self.max_revisions > 0 and self.reviser is None:
            raise ValueError("max_revisions 大於 0 要給 reviser")
        if self.gates_after_finalize and self.finalize is None:
            raise ValueError("有 gates_after_finalize 要給 finalize")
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
