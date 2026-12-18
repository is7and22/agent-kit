"""`dev.docflow`：一批文件產出摘要、結構化欄位與審稿結果的通用工作流。

業務只給設定（`DocflowConfig`），不改結構。12 個部分各是圖上一個節點，讀圖就知道在做什麼。

| 模組 | 內容 |
|---|---|
| `model` | 資料模型：`Collection`、`Item`、`Attachment`、`Group`、`Output`、`CheckResult`、`Review`、`Result` |
| `parts` | 12 個部分的 Protocol、`Part` 列舉，以及選用的 `Finalizer`、`CombineContext` |
| `defaults` | 不呼叫模型的預設實作：分組、選範例、彙總、對參考答案 |
| `llm_parts` | 呼叫模型的預設實作：摘要、四種合併、抽取（引文驗證）、評審、改寫 |
| `store` | `DocStore` port 與記憶體實作 |
| `config` | `DocflowConfig`：一個業務類型的設定 |
| `graph` | 建構器：`build_inner_graph`、`build_experiment_graph` |
| `introspect` | 中立描述（`semantic_tag = docflow.<部分>`）與 graphdoc 標籤檔 |
| `job` | 一個集合一個背景工作（`submit_collection`、`collection_task`） |
| `bench_nodes` | 拆節點的實測腳本 |
"""
from __future__ import annotations

from dev.docflow.config import DocflowConfig
from dev.docflow.defaults import (
    DefaultAggregator,
    DefaultGrouper,
    FieldMatch,
    NoExamples,
    PoolExampleSelector,
)
from dev.docflow.graph import DocflowState, ExperimentState, build_experiment_graph, build_inner_graph
from dev.docflow.introspect import describe, labels_toml
from dev.docflow.job import TASK_NAME, collection_task, submit_collection
from dev.docflow.llm_parts import (
    ConcatCombiner,
    LlmExtractor,
    LlmReviser,
    LlmSummarizer,
    MapReduceCombiner,
    RefineCombiner,
    StepJudge,
    TreeCombiner,
    default_prompt,
)
from dev.docflow.model import (
    Attachment,
    CheckResult,
    Collection,
    Evidence,
    Example,
    Group,
    Item,
    Level,
    Output,
    Result,
    Review,
    Skipped,
    Verdict,
)
from dev.docflow.parts import CombineContext, FieldSpec, Finalizer, Part, RubricItem
from dev.docflow.store import DocStore, InMemoryDocStore

__all__ = [
    "TASK_NAME", "Attachment", "CheckResult", "Collection", "CombineContext", "ConcatCombiner", "DefaultAggregator",
    "DefaultGrouper", "DocStore", "DocflowConfig", "DocflowState", "Evidence", "Example", "ExperimentState",
    "FieldMatch", "FieldSpec", "Finalizer", "Group", "InMemoryDocStore", "Item", "Level", "LlmExtractor", "LlmReviser",
    "LlmSummarizer", "MapReduceCombiner", "NoExamples", "Output", "Part", "PoolExampleSelector",
    "RefineCombiner", "Result", "Review", "RubricItem", "Skipped", "StepJudge", "TreeCombiner", "Verdict",
    "build_experiment_graph", "build_inner_graph", "collection_task", "default_prompt", "describe",
    "labels_toml", "submit_collection",
]
