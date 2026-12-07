"""節點 marker 的共用底層：`@text_reply_node` 與 `@llm_reply_node` 都走這裡。

兩個 marker 宣告的是相反的事（一個是「我沒有 token stream 但要發文字」，一個是
「我的 token stream 就是文字」），但掛 marker 與從已編譯 graph 收回來的方式一樣。
這個模組只裝那個機械部分，語意留在各自的模組裡。

私有模組：對外的入口一律是 `dev.chat.declare` 的 re-export。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langgraph.pregel import Pregel
    from langgraph.pregel._read import PregelNode


def node_callable(node: PregelNode) -> Callable[..., object] | None:
    """從 LangGraph 的 `PregelNode` 取回原始節點函式。

    `builder.add_node(name, fn)` 之後，fn 被包成 `RunnableCallable` 掛在
    `PregelNode.bound` 上，同步節點放 `.func`、非同步節點放 `.afunc`。掛 subgraph
    或 `ToolNode` 當節點時 bound 不是 `RunnableCallable`，取不到函式，回 None。

    注意 subgraph 本身取不到函式，但它內部可能有帶 marker 的節點，見
    `collect_marked_nodes` 的遞迴。
    """
    bound = node.bound
    if bound is None:
        return None
    return getattr(bound, "afunc", None) or getattr(bound, "func", None)  # 動態取值：bound 是 Runnable 聯集，只有 RunnableCallable 有 func／afunc


def _subgraph_of(node: Any) -> Any:
    """節點本身是一張已編譯 graph 的話回傳它，否則 None。

    `builder.add_node(name, compiled_subgraph)` 之後，那張 subgraph 掛在
    `PregelNode.bound` 上（取不到 `.func`／`.afunc`，所以 `node_callable` 回 None）。
    它有自己的 `.nodes`，那就是往下走的入口。
    """
    bound = getattr(node, "bound", None)  # 動態取值：LangGraph 內部結構，型別上是聯集
    if bound is None:
        return None
    return bound if isinstance(getattr(bound, "nodes", None), dict) else None  # 動態取值：LangGraph 內部結構，型別上是聯集


def collect_marked_nodes(compiled_graph: Pregel, marker: str, *, recursive: bool = False) -> set[str]:
    """回傳這張已編譯 graph 裡帶指定 marker 屬性的節點名集合。

    ## 為什麼要遞迴

    flow 可以把 `build_react_subgraph()` 的結果再掛成自己的一個節點，`@llm_reply_node`
    就貼在那張 subgraph **內部**的 `agent` 節點上。只掃最上層會收到空集合，於是
    `IntentRouter._stream` 把那個節點的每一個 token 都丟掉（`metadata['langgraph_node']`
    回的正是內層的 `agent`）。症狀是那條 flow 完全不回話，log 只有一行
    `no text emitted` warning。

    節點名是**跨 graph 取聯集**的（`langgraph_node` 只帶節點名，本來就沒有層級），
    所以往下收集與既有語意一致：不是放寬，是補齊漏掉的那幾層。

    ## 為什麼 `recursive` 預設是 False

    一律遞迴會讓同一段文字發兩次。`IntentRouter._stream` 有兩份集合，語意相反：

    | 集合 | 掃誰 | 用途 |
    | --- | --- | --- |
    | `text_reply_nodes` | 各 flow subgraph | 內部節點，**要**套 `_is_inner_node_event()` 濾掉「flow 作為 parent 節點」那一次 |
    | `parent_text_reply_nodes` | parent graph **最上層** | 直接掛在 parent 上的節點（`intercept_reply` 那些），天生沒有 `checkpoint_ns`，**不套**那個過濾 |

    一律遞迴會讓 flow 自己的內部節點名也進第二份，於是繞過過濾、發第二次。
    所以「只掃最上層」在那個呼叫點是正確的語意，遞迴與否由呼叫端按用途決定。

    `visited` 用 `id()` 去重：同一張 subgraph 被掛在兩個節點上時只走一次，
    也擋住理論上的循環引用。
    """
    names: set[str] = set()
    _collect_into(compiled_graph, marker, names, set(), recursive)
    return names


def _collect_into(
    graph: Any, marker: str, names: set[str], visited: set[int], recursive: bool
) -> None:
    if graph is None or id(graph) in visited:
        return
    visited.add(id(graph))
    for name, node in (getattr(graph, "nodes", None) or {}).items():  # 動態取值：LangGraph 內部結構，型別上是聯集
        if name.startswith("__"):        # __start__ / __end__ 等內部節點
            continue
        fn = node_callable(node)
        if fn is not None and getattr(fn, marker, False):
            names.add(name)
            continue
        if recursive:
            _collect_into(_subgraph_of(node), marker, names, visited, recursive)
