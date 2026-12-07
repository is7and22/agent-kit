"""LLM 回應處理：各引擎都需要的中立工具。

放在共用層，讓各引擎不必各自複製一份。兩份「看起來一樣」的副本沒有機制守著，
哪天分岔了也沒人知道。
"""
from __future__ import annotations


def extract_text(content: object) -> str:
    """把 LLM `response.content` 統一轉成純字串。

    相容兩種格式：純字串，以及 content block 的 list（dict 取 `text`，其他元素
    `str()`）。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text", "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content) if content else ""
