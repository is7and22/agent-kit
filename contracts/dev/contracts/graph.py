"""圖的中立描述：各執行引擎共同的頂層概念。

這個檔案刻意不出現任何引擎專屬的詞彙（`xray`、`state_path`、`depends_on` 等）。
出現了就代表抽象漏了：例如要求對方「支援 `.get_graph(xray=1)`」等於要求對方是
LangGraph，只抽到「有名字的 flow」，沒抽到「圖是什麼」。

## 兩種引擎怎麼對上

| 中立欄位 | 宣告式工作流（DSL） | 對話（LangGraph） |
|---|---|---|
| `NodeSpec.id` | `node["id"]` | 節點名 |
| `NodeSpec.kind` | `node["type"]` 映射 | 由結構推導（interrupt、conditional edge、tool 呼叫） |
| `NodeSpec.reads` | 輸入變數、state 路徑參數、prompt 的 `{var}` | 需宣告（`@node_io`） |
| `NodeSpec.writes` | 依 mode 或 handler 的 output schema | 需宣告（`@node_io`） |
| `NodeSpec.calls` | MCP 節點與 handler | tool 的 `.ainvoke()` 可推導；外部服務需宣告 |
| `EdgeSpec.condition` | 路由鍵 | `add_conditional_edges` 的 path_map key |

這張表本身就是抽象成不成立的檢驗：任何一欄只有一邊填得出來，就是抽象畫錯了位置。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable
from collections.abc import Mapping

from dev.contracts.domain_tool import Effect


class NodeKind(Enum):
    """節點在圖上扮演的角色——**中立分類，固定不擴充**。

    固定的理由：稽核產生器要對各引擎用同一套渲染邏輯。允許各引擎往這個 enum 加成員，
    渲染端就得寫引擎專屬分支，抽象等於白做。引擎專屬的細分放 `NodeSpec.semantic_tag`。
    """

    BOUNDARY = "boundary"     # start / end
    LLM = "llm"               # 呼叫模型生成
    COMPUTE = "compute"       # 確定性計算（純函式節點）
    ROUTE = "route"           # 條件分支
    INTERRUPT = "interrupt"   # 暫停等人（HITL）
    SUBGRAPH = "subgraph"     # 巢狀圖
    EXTERNAL = "external"     # 對外呼叫（tool / MCP / REST）


@dataclass(frozen=True)
class CallSpec:
    """節點對外的一次呼叫。

    `sends` 是資料治理的宣告落點：送了哪些資料類型出去（跨境與個資稽核用）。
    沒有宣告就沒有東西可比對，見 `dev.contracts.external_call`。
    """

    target: str                            # tool 名 / provider 名
    effect: Effect                         # READ / WRITE / UI —— 無預設，漏寫即報錯
    sends: tuple[str, ...] = ()            # 送出去的資料類型（跨境/PII 稽核用）
    idempotent: bool = False


@dataclass(frozen=True)
class NodeSpec:
    """一個節點對稽核產生器揭露的全部事實。

    `reads` / `writes` 用 state key，不用引擎專屬的路徑語法（點路徑由轉接層自己
    解析成 key 再填進來）。

    `writes` 的型別可選（空字串代表未宣告）。帶型別才驗得了型別相容，不帶就只驗
    key 存在。允許未宣告是為了能漸進補上，不必一次全填。
    """

    id: str
    kind: NodeKind
    reads: frozenset[str] = frozenset()
    writes: Mapping[str, str] = field(default_factory=dict)
    calls: tuple[CallSpec, ...] = ()
    semantic_tag: str | None = None        # 引擎專屬細分
    #: 一句話說明這個節點在流程裡做什麼，由 `@node_io(summary=…)` 帶進來；沒有對應
    #: 欄位的引擎維持 `None`。不用 docstring 第一行：那一行常是實作註記，不是這件事。
    summary: str | None = None
    #: 流程圖上的短標籤，由 `@node_io(label=…)` 帶進來；沒有宣告的節點為 None
    label: str | None = None


@dataclass(frozen=True)
class EdgeSpec:
    """一條邊。`condition` 為 None 表示無條件；有值時是**觸發條件的描述**。

    不是目標節點名。用目標節點名當條件會讓圖上的邊失去語意標籤，讀者只看得到
    「可能去這幾個地方」，看不到「什麼情況下走哪條」。
    """

    source: str
    target: str
    condition: str | None = None


@runtime_checkable
class GraphIntrospectable(Protocol):
    """稽核產生器眼中的「一張圖」。各引擎各自實作，產出的文件因此長得一樣。

    kit 只有這一份定義；`dev.chat.declare.GraphIntrospectable` 是它的 re-export。
    LangGraph 專屬的存取（取編譯後的圖）另見 `dev.chat.declare.FlowGraphs`。

    只是文件化契約，不擋建構。用途是產生器的能力檢查
    （`isinstance(obj, GraphIntrospectable)`），不符合時降級並在文件註明原因，
    而不是靜默省略章節。

    `graph_nodes`、`graph_edges` 必須是方法，不能是 property。`runtime_checkable` 的
    `isinstance` 會逐一 `getattr` 成員：方法只取到函式物件，property 會實際呼叫
    getter。這類存取點背後常是第一次取用才建圖，改成 property 會讓能力檢查本身觸發建圖。

    `flow_names` 例外：對話引擎（`IntentRouter`）把它做成 property，只回讀既有欄位、
    無副作用。讀取端一律用 `flow_names_of(obj)`，方法與 property 兩種都接受。
    """

    def graph_nodes(self) -> list[NodeSpec]:
        """圖上所有節點（含子圖展開後的）。"""
        ...

    def graph_edges(self) -> list[EdgeSpec]:
        """圖上所有邊。"""
        ...

    def flow_names(self) -> list[str]:
        """具名的子流程；沒有這個概念的引擎回空 list（不是錯誤）。"""
        ...


def flow_names_of(obj: object) -> list[str]:
    """讀 `flow_names`，不論它實作成方法還是 property。"""
    value = getattr(obj, "flow_names")  # 動態取值：兩種實作形態都要接受
    return list(value() if callable(value) else value)
