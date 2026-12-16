"""框架的節點與路由：LangChain `create_agent` 與它的 middleware 產生的，項目不必在標籤檔宣告。

| 東西 | 認法 | 沒宣告時 |
|---|---|---|
| middleware 節點 | 節點名是 `<middleware 名>.<hook>`（hook 是 `before_agent`、`before_model`、`after_model`、`after_agent`）；`dev.chat.thread_context` 的外層節點取同樣的形狀 | 標籤用節點名本身，`layer = "technical"` |
| create_agent 的路由函式 | `ROUTE_LABELS` 的鍵 | 用表裡的判斷文字 |
| middleware 的結果 | `EFFECT_LABELS` 的鍵（執行時由 `dev.chat.react_loop.middleware_effect` 判斷） | 圖上有 middleware 節點時整份寫進 manifest 的 `effects` |

項目在標籤檔寫了同一個節點或路由，用項目的（middleware 節點照樣是技術層）。
"""

from __future__ import annotations

import re
from types import MappingProxyType

#: middleware 節點名：`<middleware 名>.<hook>`
_MIDDLEWARE_NODE = re.compile(r"^.+\.(before_agent|before_model|after_model|after_agent)$")

#: create_agent 的路由函式 → 菱形裡的判斷
ROUTE_LABELS = MappingProxyType(
    {
        "model_to_tools": "要呼叫工具嗎？",
        "tools_to_model": "工具跑完，回到模型？",
        "model_to_model": "結構化輸出好了嗎？",
        "jump_edge": "middleware 要跳到哪？",
        # kit 外層的整段對話上限（`dev.chat.thread_context`）
        "route_after_thread_turn_limit": "整段對話到上限了嗎？",
    }
)

#: LangChain 常用 middleware 的結果 → 領域層的那一句。只在它真的起作用時出現
EFFECT_LABELS = MappingProxyType(
    {
        "limit_reached": "查到上限，用手上的資料回答",
        "tool_limited": "這項查詢到上限，改用手上的資料",
        "context_trimmed": "前文太長，已精簡",
        "thread_limit_reached": "這段對話已到上限",
    }
)


def is_middleware_node(graph_node_id: str) -> bool:
    """圖節點 id（子圖內是 `外層:內層`）的最後一段是 middleware 節點。"""
    return bool(_MIDDLEWARE_NODE.match(graph_node_id.rsplit(":", 1)[-1]))


__all__ = ["EFFECT_LABELS", "ROUTE_LABELS", "is_middleware_node"]
