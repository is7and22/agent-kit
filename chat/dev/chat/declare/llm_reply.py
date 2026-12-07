"""`@llm_reply_node` marker：節點自己宣告「我的 LLM token stream **就是**要給使用者
看的回覆」。

## 與 `@text_reply_node` 的分工

| | 貼在哪 | 宣告了什麼 |
|---|---|---|
| `@text_reply_node` | **不呼叫 LLM** 的樣板回覆節點 | 我的 AIMessage 要由 SSE 層手動發成文字 |
| `@llm_reply_node` | **呼叫 LLM 且輸出給使用者看**的節點 | 我的 token stream 要原樣串給使用者 |

## 為什麼是白名單

LLM 常被用於**內部用途**：抽欄位值、抽關鍵字、分類意圖。那些輸出是中間結果，
不是回覆。若預設「任何節點的 LLM token 都串給使用者」（fail open），抽取節點的
輸出會混進回覆，例如回覆開頭多出幾個被抽出來的關鍵字，看起來像模型講話結巴。

這不是哪一個節點的疏漏，是預設方向錯了：新增任何一個用 LLM 做內部處理的節點，
作者若不知道這條規則，洩漏就是預設結果。所以改成白名單，**沒宣告就不串**
（fail closed）。

漏貼的後果是「該出現的回覆不見了」，一樣是靜默的；差別在於它**立刻可見**
（開發時第一次跑就會發現），而洩漏是看起來還算正常的髒字串，可以在正式環境
活很久。

## 誰貼了

`dev.chat.flow_builders.build_react_subgraph()` 的 `agent_node`：那是通用的 ReAct
迴圈，它的 LLM 輸出本來就是要給使用者的回覆。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langgraph.pregel import Pregel

from dev.chat.declare._node_markers import collect_marked_nodes

_MARKER = "__llm_reply_node__"


def llm_reply_node(fn):
    """宣告：這個節點的 LLM token stream 是要給使用者看的回覆。

    不改變被裝飾函式的行為，只掛一個屬性——「這個節點的 token 該不該外流」由這個
    marker 回答，「怎麼串出去」是 `IntentRouter._stream` 的職責。
    """
    setattr(fn, _MARKER, True)
    return fn


def collect_llm_reply_nodes(compiled_graph: Pregel, *, recursive: bool = False) -> set[str]:
    """回傳這張已編譯 graph 裡帶 `@llm_reply_node` 宣告的節點名集合。"""
    return collect_marked_nodes(compiled_graph, _MARKER, recursive=recursive)
