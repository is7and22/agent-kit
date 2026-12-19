"""`dev.contracts`：節點與工具的宣告詞彙（ports 層）。

對話引擎（LangGraph）與其他執行引擎的頂層概念一致：有向圖、節點有 I/O 契約、
狀態流過、對外有呼叫。這個套件放兩邊共用的宣告，讓實作者滿足介面就能接上，
不必各自複製一份。

## 規則

1. 葉節點：不 import 任何引擎或項目模組。
2. 只放宣告與詞彙，不放執行機制。規則的定義共用，套用到各自節點表示的方式
   留在各引擎的轉接層。
3. 命名空間套件：`dev/` 這一層不得有 `__init__.py`，否則其他 `dev.*` 子套件
   會 import 不到，而且不會有清楚的錯誤訊息。

## 內容

| 模組 | 宣告什麼 |
|---|---|
| `graph` | 圖的中立描述：`NodeSpec`、`EdgeSpec`、`CallSpec`、`NodeKind` |
| `node_io` | 節點讀寫哪些 state key（`@node_io`）、流程圖標籤 |
| `node_base` | 節點的基底類別（`NodeBase`、`EntityExtractor`）：有沒有做由繼承保證 |
| `node_contract` | 驗證上游輸出是否滿足下游讀取（`validate_node_contracts`） |
| `domain_tool` | tool 的副作用類別（`Effect`），`effect` 無預設值，漏寫即 `TypeError` |
| `checkpoint` | 12 面向設計檢查點（`@implements`） |
| `capability` | 能力宣告與發放（`@requires_capability`、`grant`） |
| `external_call` | 對外資料流宣告（`ExternalDataFlow`） |
| `llm` | LLM 回應正規化（`extract_text`） |
| `run_config` | 執行期設定的鍵與讀取 |
| `inference` | 推論呼叫的優先序與時限（`call_policy`、`with_call_policy`）、超載／逾時／設定錯／模型錯誤四類 |
| `submit` | 派背景工作的 port（`TaskSubmitter`） |
| `tool_access` | 節點要哪些 tool、組裝時只發宣告的那些（`@requires_tools`、`grant_tools`） |
| `model_guard` | 模型呼叫護欄的介面：遮罩器（`Masker`）、輸出檢查（`OutputCheck`）、錯誤類與「有沒有帶」的標記 |
| `guardrail` | 護欄政策：rail、指法、標準出處，與三條組裝期斷言（`GuardrailPolicies`） |
| `standard_ref` | 標準出處（`StandardRef`、`LOCAL`） |
| `slot` | 表單欄位宣告（`SlotSpec`） |
| `doc_config` | 文件產生器的設定 schema（`GeneratorConfig`） |
| `invariant` | 不變量檔 schema 與檢查登記表（`InvariantSpec`、`InvariantRegistry`） |
"""
from __future__ import annotations

from dev.contracts.capability import (
    Capability,
    grant,
    required_capabilities,
    requires_capability,
)
from dev.contracts.checkpoint import (
    CHECKPOINT_IDS,
    CHECKPOINT_LABELS,
    Checkpoint,
    implements,
)
from dev.contracts.domain_tool import Effect, domain_tool
from dev.contracts.external_call import ExternalDataFlow
from dev.contracts.graph import (
    CallSpec,
    EdgeSpec,
    GraphIntrospectable,
    NodeKind,
    NodeSpec,
)
from dev.contracts.llm import extract_text
from dev.contracts.node_contract import ContractIssue, validate_node_contracts
from dev.contracts.node_io import mark_node, node_io, route_labels

__all__ = [
    "CHECKPOINT_IDS",
    "CHECKPOINT_LABELS",
    "CallSpec",
    "Capability",
    "Checkpoint",
    "ContractIssue",
    "EdgeSpec",
    "Effect",
    "ExternalDataFlow",
    "GraphIntrospectable",
    "NodeKind",
    "NodeSpec",
    "domain_tool",
    "extract_text",
    "grant",
    "implements",
    "mark_node",
    "node_io",
    "required_capabilities",
    "requires_capability",
    "route_labels",
    "validate_node_contracts",
]
