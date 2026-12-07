"""`@text_reply_node` marker：節點自己宣告「我產出的 AIMessage 需要由 SSE 層手動
發成文字」。

## 為什麼是宣告不是名單

若由 router 維護一份「樣板回覆節點名」的硬編碼名單，任何 flow 新增一個不呼叫 LLM
的回覆節點而忘了回去補名字，該節點的回覆就**靜默不會送給使用者**：不報錯，log
只有一行 `no text emitted` warning，而 flow 作者在自己的檔案裡看不到這個約束。

節點會不會發文字只有寫那個節點的人知道，所以宣告貼在節點函式上；忘了貼的後果也
只在那一個節點身上。

## 為什麼有 LLM 的節點不需要貼

走 LLM 的節點在 `astream_events` 會自然產生 `on_chat_model_stream`（另由
`@llm_reply_node` 決定要不要外流）。這個 marker 只針對「沒有 token stream、但有話
要說」的節點：樣板回覆、固定拒絕訊息、失敗回報。

## 收集時機

`IntentRouter` 對每個 flow subgraph 呼叫 `collect_text_reply_nodes()`，彙整成一份
節點名集合給 `_stream` 用。名稱跨 flow 取聯集：`on_chain_end` 事件只帶節點名，
本來就沒有 flow 維度可分。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langgraph.pregel import Pregel

from dev.chat.declare._node_markers import collect_marked_nodes

_MARKER = "__text_reply_node__"


def text_reply_node(fn):
    """宣告：這個節點不經 LLM token stream，但它回傳的 AIMessage 要送給使用者。

    不改變被裝飾函式的行為，只掛一個屬性——「這個節點負責發文字」由這個 marker
    回答，「發出去長什麼樣」是 `IntentRouter._stream` 的職責，兩者不混在一起。
    """
    setattr(fn, _MARKER, True)
    return fn


def collect_text_reply_nodes(compiled_graph: Pregel, *, recursive: bool = False) -> set[str]:
    """回傳這張已編譯 subgraph 裡帶 `@text_reply_node` 宣告的節點名集合。"""
    return collect_marked_nodes(compiled_graph, _MARKER, recursive=recursive)


def assert_collectable(compiled_graph: Pregel, expected: str) -> None:
    """建構期哨兵：確認 marker 真的收得到，收不到就當場 raise。

    `collect_text_reply_nodes()` 取原始函式的路徑（`PregelNode.bound.afunc`）走的是
    LangGraph 的內部結構，不是它承諾的公開 API。哪天升級把這條路徑改掉，收集會
    默默變成空集合，回覆就再次靜默消失——正是這個模組要消滅的那種失效方式。
    所以由 `build_static_reply_subgraph()`（每次組 agent 都會跑到，它的 `reply`
    節點必定帶 marker）在編譯後立刻自我驗證一次：壞掉的話 agent 組裝當下就炸，
    不會拖到某個使用者送出訊息、少收到一段回覆才發現。
    """
    if expected not in collect_text_reply_nodes(compiled_graph):
        raise RuntimeError(
            f"text_reply marker 收集失效：節點 {expected!r} 帶了 @text_reply_node 卻收不到。"
            f"LangGraph 內部結構可能已改變，請檢查 dev/chat/declare/_node_markers.py 的 node_callable()"
        )
