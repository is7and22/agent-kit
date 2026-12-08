"""元件圖：每個 flow 一張 Mermaid，只畫圖內的節點與工具。

稽核狀態（未宣告、無法判定）刻意不上圖：圖回答「長什麼樣」，表回答「對不對」。
混在一起，圖會因為補宣告而變動，而它應該只因為架構變動而變動。
"""
from __future__ import annotations

import re
from typing import Any

_UNSAFE = re.compile(r"[^0-9A-Za-z_]")


def _mid(node_id: str) -> str:
    return "N_" + _UNSAFE.sub("_", node_id)


def _text(value: str) -> str:
    return value.replace('"', "&quot;")


def component_mermaid(component: dict[str, Any], tool_effects: dict[str, str]) -> list[str]:
    lines = ["```mermaid", "flowchart TB"]
    ids = {n["id"] for n in component["nodes"]}
    for node in component["nodes"]:
        local = node["id"].rpartition(":")[2]
        parts = [local] + ([node["label"]] if node["label"] else [])
        parts += [f"→ {t}（{tool_effects.get(t, '?')}）" for t in node["tools"]]
        lines.append(f'    {_mid(node["id"])}["{_text("<br/>".join(parts))}"]')
    needs_end = False
    seen: set[str] = set()
    for edge in component["edges"]:
        target = edge["target"]
        if target not in ids:
            needs_end = True
            target_id = "N_END"
        else:
            target_id = _mid(target)
        arrow = f'-.->|"{_text(edge["label"])}"|' if edge["label"] else "-->"
        line = f"    {_mid(edge['source'])} {arrow} {target_id}"
        if line not in seen:   # 離開 flow 的多條邊（到 END、到確認閘門）畫成一條
            seen.add(line)
            lines.append(line)
    if needs_end:
        lines.append('    N_END(["離開 flow"])')
    lines.append("```")
    return lines
