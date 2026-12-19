# dev-contracts

節點與工具的宣告詞彙。對話引擎與其他執行引擎共用的宣告放這裡：圖的中立描述、
節點讀寫的 state key、tool 的副作用類別、設計檢查點、能力宣告、執行期設定的鍵。
v0.5.0 起另有：節點要哪些 tool（`tool_access`）、護欄政策（`guardrail`）、標準出處
（`standard_ref`）、表單欄位（`slot`），以及文件產生器的設定與不變量檔 schema
（`doc_config`、`invariant`）。產生器本身在 `dev-graphdoc`。
另有推論呼叫的優先序與時限宣告、超載／逾時／設定錯／模型錯誤四類（`inference`），以及派背景
工作的 port（`submit`）；讀它們的轉接在 `dev-infra`，用法見 `dev-infra` 的 README。

`model_guard` 放模型呼叫護欄的介面（遮罩器、輸出檢查、兩種錯誤類），實作是 `dev-infra` 的 `ModelGuard`。

`node_base` 放節點的基底類別：節點寫成物件、繼承 `NodeBase` 或 `EntityExtractor`，沒寫完抽象方法就建不出來，
`dev-graphdoc` 因此不必讀宣告就知道有沒有接上。

只放宣告，不放執行機制；不依賴其他 `dev-*` 子套件（葉節點）。

## 注入什麼

沒有。本套件只有型別、裝飾器與純函式，不取任何外部資源。

## 最小用法

```python
from typing import TypedDict

from dev.contracts import Effect, domain_tool
from dev.contracts.node_io import node_io


class State(TypedDict, total=False):
    draft: str
    summary: str


@domain_tool(effect=Effect.READ)
def lookup_record(record_id: str) -> dict:
    """依 id 讀一筆紀錄。"""
    return {"id": record_id}


@node_io(summary="摘要草稿", label="摘要", reads=("draft",), writes={"summary": "草稿前 100 字"})
async def summarize(state: State) -> dict:
    return {"summary": state["draft"][:100]}
```

`dev.contracts.node_contract.validate_node_contracts()` 用這些宣告檢查「下游讀的
key，上游有沒有人寫」。`dev.contracts.run_config.build_run_config()` 組出 graph 的
config：租戶、使用者、thread 放 `configurable`，呼叫端給的 `callbacks` 原樣放進去。
