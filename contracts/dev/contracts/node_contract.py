"""節點契約驗證：上游輸出是否滿足下游讀取。

共用的是規則定義，不是執行方式：這裡吃 `dev.contracts.graph` 的 `NodeSpec` /
`EdgeSpec`，不認識任何引擎的節點表示。各引擎的轉接層把自己的節點翻成中立型別再送
進來，這個套件因此能維持葉節點。

## 這條規則抓什麼

「有節點讀 `X`，但它之前沒有任何節點寫 `X`，`X` 也不是外部輸入」代表資料流有
斷點：那個節點永遠讀到 None，而 `state.get("X")` 不會報錯。症狀出現在很後面，
離原因很遠。

## 跨回合狀態

單次執行的工作流裡，「上游沒人寫」必定是斷點。對話引擎則是跨回合的：上一輪寫入、
經 checkpointer 持久化的欄位（例如表單填寫進度），下一輪從入口節點就讀得到。在單次
圖上它確實「沒有上游」，但那是設計，不是斷點。

所以 `persisted_keys` 要顯式宣告，而且與 `external_keys` 分開：前者是上一輪的
自己寫入的，後者是這一輪的圖之外寫入的。兩者該問的問題不同：外部輸入問「誰提供」，
跨回合狀態問「哪個節點負責初始化」。

## 邊界

只驗 key 的可達性，不驗型別相容。各引擎的 `writes` 型別填齊之前做型別檢查會產生
大量假警報，只會讓人學會忽略警告。
"""
from __future__ import annotations

from dataclasses import dataclass

from dev.contracts.graph import EdgeSpec, NodeKind, NodeSpec


@dataclass(frozen=True)
class ContractIssue:
    """一筆契約問題。`node_id` 是**讀不到東西的那個節點**，不是漏寫的那個
    ——後者可能根本不存在，那正是問題本身。"""

    node_id: str
    missing_key: str
    available: tuple[str, ...]

    def __str__(self) -> str:
        preview = "、".join(f"`{k}`" for k in self.available[:6]) or "（無）"
        return (
            f"節點 `{self.node_id}` 讀 `{self.missing_key}`，"
            f"但上游沒有任何節點寫它，也不是外部輸入。可用的：{preview}"
        )


def _upstream_of(node_id: str, edges: list[EdgeSpec]) -> set[str]:
    """`node_id` 的所有上游（遞移閉包）。

    走圖而不是只看直接前驅：`A → B → C` 時 A 寫的東西 C 也讀得到。
    有環時靠 `seen` 收斂。對話流程的重入（節點回到自己）本來就會形成環，不是異常。
    """
    seen: set[str] = set()
    frontier = {e.source for e in edges if e.target == node_id}
    while frontier:
        seen |= frontier
        frontier = {
            e.source for e in edges if e.target in frontier and e.source not in seen
        }
    return seen


def validate_node_contracts(
    nodes: list[NodeSpec],
    edges: list[EdgeSpec],
    *,
    external_keys: frozenset[str] = frozenset(),
    persisted_keys: frozenset[str] = frozenset(),
) -> list[ContractIssue]:
    """回傳所有「讀得到卻沒人寫」的問題。空清單＝沒問題。

    `external_keys`：由這一輪的圖之外提供的 state key（例如路由層在 flow 之外寫入的
    `messages`、`intent`，或工作流的初始欄位）。

    `persisted_keys`：由上一輪的自己寫入、經 checkpointer 帶過來的 key，見模組
    docstring「跨回合狀態」。單次執行的工作流這個永遠是空的。

    兩者都要由呼叫端顯式傳入。漏傳會讓每個外部輸入都變成假警報，假警報多了這個檢查
    就會被關掉，那比沒有檢查更糟。
    """
    by_id = {n.id: n for n in nodes}
    issues: list[ContractIssue] = []

    for node in nodes:
        if node.kind is NodeKind.BOUNDARY or not node.reads:
            continue
        available = set(external_keys) | set(persisted_keys)
        for upstream_id in _upstream_of(node.id, edges):
            upstream = by_id.get(upstream_id)
            if upstream:
                available |= set(upstream.writes)
        for key in sorted(node.reads - available):
            issues.append(
                ContractIssue(node.id, key, tuple(sorted(available)))
            )
    return issues
