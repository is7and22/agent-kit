"""節點種類：模型、規則、工具、混合、無。能從程式推的一定推，宣告只補推不出的。

| 種類 | 怎麼推 |
|---|---|
| `model` | 節點碰得到提示詞或模型物件（見 `usage`），或貼了 `@llm_reply_node` |
| `tool` | 工具節點，或經 `grant_tools` 拿到工具 |
| `mixed` | 上面兩種都有 |
| `rule` | 貼了 `@text_reply_node`（宣告不呼叫模型）。其他的推不出：看不到模型不等於沒有用 |
| `none` | 推不出，也沒宣告 |

推出 `model` 或 `tool` 而宣告 `mixed` 不算衝突：推的只看得到其中一半。其餘不一致是衝突，以推出來的為準。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from dev.graphdoc.usage import Usage

_PARTS_OF_MIXED = frozenset({"model", "tool"})


def infer_kind(node: Mapping[str, Any], usage: Usage, llm_reply: bool, text_reply: bool) -> str | None:
    model = usage.model or llm_reply
    tools = usage.tools or bool(node["tools"])
    if model and tools:
        return "mixed"
    if model:
        return "model"
    if tools:
        return "tool"
    return "rule" if text_reply else None


def add_kinds(nodes: list[dict[str, Any]], usages: Mapping[str, Usage], declared: Mapping[str, str],
              markers: Mapping[str, tuple[bool, bool]]) -> list[dict[str, str]]:
    """替每個節點補 `kind`、`kind_source`、`prompts`，回傳宣告與推論衝突的清單。

    `markers` 是 `{節點 id: (有 @llm_reply_node, 有 @text_reply_node)}`。"""
    unknown = sorted(set(declared) - {n["id"] for n in nodes})
    if unknown:
        raise ValueError(f"node_kinds 寫了圖上沒有的節點 id：{unknown}；圖上的節點 id：{[n['id'] for n in nodes]}")
    conflicts: list[dict[str, str]] = []
    for node in nodes:
        usage = usages.get(node["id"], Usage())
        inferred = infer_kind(node, usage, *markers.get(node["id"], (False, False)))
        said = declared.get(node["id"])
        kind: str = said or "none"
        source: str | None = "declared" if said else None
        widened = said == "mixed" and inferred in _PARTS_OF_MIXED
        if inferred is not None and not widened:
            kind, source = inferred, "inferred"
            if said is not None and said != inferred:
                conflicts.append({"node": node["id"], "inferred": inferred, "declared": said})
        node.update(kind=kind, kind_source=source, prompts=sorted(usage.prompts))
    return conflicts
