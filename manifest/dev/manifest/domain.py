"""領域層：一輪走過的步驟 → 給非技術人看的幾句話（做了什麼、對誰）。

紀錄頁、文件區預設顯示這一層；技術層（節點 id、middleware 原名、耗時、token）直接畫步驟本身。
前端照同一套規則實作，這裡是規則的參考實作，也給 Python 端（測試、匯出）用。

步驟的形狀是紀錄 `timing.nodes[]`：`{"node", "tool_calls"?, "effect"?}`。`STEP_FINISHED` 事件
對應的是 `stepName`、`metadata.toolCalls`、`metadata.effect`，用 `step_from_event` 換成同一個形狀。

每一步依序：

1. 節點不在 manifest 裡：不畫（舊紀錄要用它自己那一版 manifest 畫，新舊不混）
2. 有工具呼叫：每個呼叫一句，`tools[].label`（沒宣告用工具名），有對象時接「：<對象>」
3. 節點不是技術層（`metadata.layer` 不是 `"technical"`）：節點的 `label`。沒起作用的 middleware 節點是技術層，不畫
4. 有結果種類：接著寫 `effects[].label`（沒有這一句用結果 id）。技術層節點只出這一句
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from dev.manifest.model import TECHNICAL, Manifest


def step_from_event(step_name: str, metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """`STEP_FINISHED` 的 `stepName` 與 `metadata` → 紀錄 `timing.nodes[]` 的形狀。"""
    meta = metadata or {}
    return {"node": step_name, "tool_calls": list(meta.get("toolCalls") or ()), "effect": meta.get("effect")}


def domain_lines(manifest: Manifest, steps: Iterable[Mapping[str, Any]]) -> list[str]:
    """依模組 docstring 的規則，把步驟換成領域層的句子。"""
    nodes = {n.id: n.metadata for n in manifest.nodes}
    tools = {t.name: t.label for t in manifest.tools or ()}
    effects = {e.id: e.label for e in manifest.effects or ()}
    out: list[str] = []
    for step in steps:
        meta = nodes.get(str(step.get("node")))
        if meta is None:
            continue
        calls = step.get("tool_calls") or ()
        effect = step.get("effect")
        if calls:
            for call in calls:
                label = tools.get(str(call.get("name")), str(call.get("name")))
                target = call.get("target")
                out.append(f"{label}：{target}" if target else label)
        else:
            # 非技術層的節點（例 子圖的模型節點）有結果時，自己的標籤照出，結果接在後面
            if meta.layer != TECHNICAL:
                out.append(meta.label)
            if effect:
                out.append(effects.get(str(effect), str(effect)))
    return out


__all__ = ["domain_lines", "step_from_event"]
