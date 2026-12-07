"""`domain_tool`：包裝 LangChain `@tool`，強制宣告副作用。

判斷一個 tool 會不會寫入，若靠靜態掃描去「偵測」HTTP 寫入呼叫，換一個 HTTP
client 或呼叫方式就會靜默漏掉，而且「掃描結果是空的」與「確實沒有寫入」長得一樣。
這裡改成建構時強制宣告：`effect` 沒有預設值，漏寫就在定義 tool 時 `TypeError`，
沒宣告副作用的 tool 進不了 tools 目錄。

放在共用層而不是某個項目底下：多個 agent 共用同一個 `Effect`，跨 agent 比較
宣告值才有意義。項目的 tool 一律用 `domain_tool`，不直接用裸
`langchain_core.tools.tool`；呼叫端可以用靜態檢查擋下裸 `@tool`。
"""
from __future__ import annotations

from collections.abc import Callable
from enum import Enum

from langchain_core.tools import BaseTool
from langchain_core.tools import tool as _langchain_tool


class Effect(str, Enum):
    """tool 的副作用類別。"""

    READ = "read"      # 唯讀查詢，無副作用
    WRITE = "write"    # 會改變後端狀態（建立、更新紀錄等）
    UI = "ui"          # 純 UI 呈現：後端攔截 output，tool 本身不做事


def domain_tool(*, effect: Effect, idempotent: bool = False) -> Callable[[Callable[..., object]], BaseTool]:
    """包裝 `langchain_core.tools.tool`。`effect` 為必填參數，沒有預設值。

    宣告值存進回傳的 `BaseTool.metadata`（`effect`、`idempotent`），事件串流與
    圖的產生器可以直接讀，例如 `mutating = effect == "write"`。
    """
    def decorator(func: Callable[..., object]) -> BaseTool:
        wrapped = _langchain_tool(func)
        wrapped.metadata = {
            **(wrapped.metadata or {}),
            "effect": effect.value,
            "idempotent": idempotent,
        }
        return wrapped
    return decorator
