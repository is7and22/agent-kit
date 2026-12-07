"""GraphIntrospectable：文件產生器與內省工具需要的 agent 介面宣告。

只是文件化契約，不做執行期強制：沒有任何地方用這個 Protocol 擋 agent 的建構或
呼叫，缺了這個介面的 agent 一樣能正常跑。唯一用途是內省工具產圖前的能力檢查
（`isinstance(agent, GraphIntrospectable)`）；不符合時降級，只產出不依賴 agent
內省的最上層圖。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class GraphIntrospectable(Protocol):
    """由具名 flow 組成的 agent（Routing pattern）在稽核文件產生器眼中的最小介面。"""

    @property
    def flow_names(self) -> list[str]:
        """已註冊的 flow 名稱，供列舉每個 flow 是否要展開 Component 圖。"""
        ...

    def get_flow_graph(self, name: str):
        """回傳指定 flow 的已編譯 subgraph，需支援 `.get_graph(xray=1)`。"""
        ...

    def get_compiled_graph(self):
        """整體 compiled graph，附錄「原始 LangGraph 結構」用，需支援 `.get_graph(xray=1)`。

        **這個成員必須是方法，不能是 property。** `runtime_checkable` Protocol 的
        `isinstance` 用 `getattr` 逐一探測成員：成員是方法時只取到函式物件，是
        property 時會**實際呼叫 getter**。這個存取點背後是 lazy compile，做成
        property 的話：

          1. `isinstance(agent, GraphIntrospectable)` 會順帶把整張圖編譯掉。
          2. 編譯失敗時（例如依賴還沒就緒），`isinstance` 直接拋例外而不是回
             `False`，能力探測變成故障點。

        `flow_names` 是 property 但不受影響：它只回讀既有欄位，無副作用、不會拋。
        """
        ...
