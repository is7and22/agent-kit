"""對話引擎的 adapter：把 LangGraph 編譯後的圖翻譯成 `dev.contracts.graph` 的中立描述。

adapter 屬於各引擎自己，不放 `contracts`：中立層只定義「圖長什麼樣」，怎麼從
LangGraph 讀出那個形狀是對話引擎的實作細節。

## 事實從哪來

| 中立欄位 | 來源 |
|---|---|
| `id` | 圖上的節點名 |
| `kind` | 執行期內省：節點有無 `interrupt()`／`ToolNode`／conditional edge |
| `reads` / `writes` | `@node_io` 宣告，見下方 |
| `calls` | `ToolNode.tools_by_name` |
| `condition` | `add_conditional_edges` 的 path_map key |

## reads / writes 為什麼是宣告而不是推導

對話側的節點是 Python 函式，`state.get("x")` 這種讀取要靠 AST 或正則猜，而猜會錯
（例如某個 key 只出現在 docstring 裡也會被當成讀取）。所以不推斷，要宣告，然後
檢查宣告。

`@node_io` 的名字在模組載入當下就核對是否存在於 `ChatState`，打錯直接 raise：
打錯 state key 不會有執行期錯誤（`state.get("typo")` 只是回 None），那層驗證是
唯一會說話的地方。
"""
from __future__ import annotations

from dev.contracts.graph import EdgeSpec, NodeKind, NodeSpec


def _node_function(node_data):
    """從 LangGraph 的節點 data 取出實際的 Python 函式（可能被 runnable 包一層）。"""
    # `afunc` 排在前面：async 節點包成 `RunnableCallable` 時實際函式在 `.afunc`，
    # `.func` 是 None。只找 `.func` 會讓所有宣告都讀不到，看起來像「沒有人宣告」。
    for attr in (None, "afunc", "func", "bound", "runnable"):
        candidate = node_data if attr is None else getattr(node_data, attr, None)
        if candidate is None:
            continue
        # `__node_label__` 也算宣告：框架節點與單節點 flow 只有標籤、沒有 node_io
        if any(hasattr(candidate, a) for a in ("__node_reads__", "__node_writes__", "__node_label__")):
            return candidate
        inner = getattr(candidate, "__wrapped__", None)  # 動態取值：functools.wraps 才會留 __wrapped__，沒包的沒有
        if inner is not None and any(hasattr(inner, a) for a in ("__node_reads__", "__node_label__")):
            return inner
    return None


def _tool_names(node_data) -> tuple[str, ...]:
    """節點綁給 LLM 的 tool（ReAct 型 flow 走這條）。

    讀編譯後圖上的 `ToolNode` 物件本身，不用 AST 猜：`ToolNode.tools_by_name` 是它
    自己的宣告。用 AST 找字面 tool 名，對建構子注入 tools 的 ReAct agent 會回 0 個。
    """
    for attr in (None, "bound", "afunc", "func"):
        candidate = node_data if attr is None else getattr(node_data, attr, None)
        by_name = getattr(candidate, "tools_by_name", None)  # 動態取值：LangGraph 內部結構，型別上是聯集
        if by_name:
            return tuple(sorted(by_name))
    return ()


def _classify(node_id: str, node_data, interrupting: set[str], routing: set[str]) -> NodeKind:
    """節點角色。順序有意義：先問「會不會暫停等人」，那是最強的語義。"""
    if node_id in ("__start__", "__end__"):
        return NodeKind.BOUNDARY
    if node_id in interrupting:
        return NodeKind.INTERRUPT
    if _tool_names(node_data):
        return NodeKind.EXTERNAL
    if node_id in routing:
        return NodeKind.ROUTE
    return NodeKind.COMPUTE


def graph_nodes(graph, interrupting: set[str], routing: set[str]) -> list[NodeSpec]:
    """LangGraph 的節點 → 中立 `NodeSpec`。"""
    specs: list[NodeSpec] = []
    for node_id, node in graph.nodes.items():
        fn = _node_function(node.data)
        tools = _tool_names(node.data)
        specs.append(NodeSpec(
            id=node_id,
            kind=_classify(node_id, node.data, interrupting, routing),
            reads=frozenset(getattr(fn, "__node_reads__", ()) if fn else ()),  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
            writes=dict(getattr(fn, "__node_writes__", {}) if fn else {}),  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
            # tool 的 effect 由 `@domain_tool` 宣告，這裡只記錄「這個節點會呼叫誰」；
            # 完整的 CallSpec（含 effect / sends）由稽核產生器合併 tool 語意後補齊。
            semantic_tag=("tools:" + "、".join(tools)) if tools else None,
            summary=getattr(fn, "__node_summary__", None) if fn else None,  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
            label=getattr(fn, "__node_label__", None) if fn else None,  # 動態取值：自家掛在函式上的標記屬性，沒標的節點沒有
        ))
    return specs


def graph_edges(graph) -> list[EdgeSpec]:
    """LangGraph 的邊 → 中立 `EdgeSpec`。

    `edge.data` 是 conditional edge 的 path_map key，也就是**觸發條件**。
    它等於目標節點名時（identity map）代表那條邊在圖上沒有語意標籤。這裡如實反映，
    不代為美化：產物要能看出哪些邊沒有真實條件。
    """
    return [
        EdgeSpec(source=e.source, target=e.target, condition=e.data or None)
        for e in graph.edges
    ]
