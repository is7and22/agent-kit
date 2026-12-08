"""圖的內省介面。

`GraphIntrospectable` 只有一份定義，在 `dev.contracts.graph`；這裡 re-export，舊的
import 路徑照舊可用。

**語意已變（v0.5.0）**：舊版本這個名字的成員是 `flow_names`／`get_flow_graph`／
`get_compiled_graph`。現在它是中立版（`graph_nodes`／`graph_edges`／`flow_names`）。
只實作舊三個成員的類別，`isinstance(obj, GraphIntrospectable)` 會從 True 變成
False；要改實作 `FlowGraphs`，或補上 `graph_nodes`、`graph_edges`。

`FlowGraphs` 是 LangGraph 專屬的部分：取各 flow 與整張的已編譯圖，產生器畫圖用。
它不放 `dev.contracts`：中立層不得出現引擎專屬的詞彙。
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from dev.contracts.graph import GraphIntrospectable

__all__ = ["FlowGraphs", "GraphIntrospectable"]


@runtime_checkable
class FlowGraphs(Protocol):
    """由具名 flow 組成的 LangGraph agent（Routing pattern）提供的已編譯圖。

    只是文件化契約，不做執行期強制；用途是產生器的能力檢查。
    """

    @property
    def flow_names(self) -> list[str]:
        """已註冊的 flow 名稱。property：只回讀既有欄位，無副作用、不會拋。"""
        ...

    def get_flow_graph(self, name: str) -> Any:
        """回傳指定 flow 的已編譯 subgraph，需支援 `.get_graph(xray=1)`。"""
        ...

    def get_compiled_graph(self) -> Any:
        """整張已編譯的圖，需支援 `.get_graph(xray=1)`。

        **必須是方法，不能是 property。** `runtime_checkable` 的 `isinstance` 會逐一
        `getattr` 成員，是 property 時會實際呼叫 getter。這個存取點背後是 lazy
        compile：做成 property 的話，`isinstance` 會順帶編譯整張圖，編譯失敗時直接
        拋例外而不是回 False。
        """
        ...
