"""Tool 事實：語意（`@domain_tool(effect=)`）、契約（args schema）、錯誤宣告。

只讀 tool 物件自己帶的宣告，不掃 tool 函式體：

- 語意：`metadata["effect"]`、`metadata["idempotent"]`。沒有 effect 就是「未宣告」
  （裸 `@tool`）
- 契約：`tool_call_schema`（LLM 看得到的參數；注入的參數不在裡面）
- 錯誤：`handle_tool_error`、`handle_validation_error`，LangChain 的 tool 自帶的宣告。
  函式體裡的 `except` 不掃
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from dev.graphdoc.text import UNDECLARED


def describe_error_handler(handler: object) -> str:
    """`handle_tool_error`／`handle_validation_error` 的宣告值 → 一句話。"""
    if handler is None or handler is False:
        return "不處理，例外往外拋"
    if handler is True:
        return "例外訊息轉成 tool 結果回給 LLM"
    if isinstance(handler, str):
        return "回固定訊息給 LLM"
    return f"自訂處理：`{getattr(handler, '__name__', type(handler).__name__)}`"  # 動態取值：只用於顯示


def _schema(tool: Any) -> tuple[list[str], list[str]]:
    schema = getattr(tool, "tool_call_schema", None)  # 動態取值：BaseTool 子類才有
    if isinstance(schema, Mapping):
        props = schema.get("properties", {})
        return list(props), list(schema.get("required", []))
    if schema is not None and hasattr(schema, "model_json_schema"):
        js = schema.model_json_schema()
        return list(js.get("properties", {})), list(js.get("required", []))
    return [], []


def tool_fact(name: str, tool: Any | None, used_by: list[str]) -> dict[str, Any]:
    if tool is None:
        return {
            "name": name, "declared": False, "effect": None, "idempotent": None,
            "args": [], "required": [], "description": None,
            "on_error": None, "on_validation_error": None, "used_by": used_by,
            "missing": "tool 目錄裡沒有這個名稱，讀不到它的宣告",
        }
    meta = dict(getattr(tool, "metadata", None) or {})  # 動態取值：BaseTool.metadata 可能是 None
    effect = meta.get("effect")
    args, required = _schema(tool)
    description = (getattr(tool, "description", "") or "").strip().splitlines()  # 動態取值：只用於顯示
    return {
        "name": name,
        "declared": effect is not None,
        "effect": effect,
        "idempotent": meta.get("idempotent") if effect is not None else None,
        "args": args,
        "required": required,
        "description": description[0] if description else None,
        "on_error": describe_error_handler(getattr(tool, "handle_tool_error", None)),  # 動態取值：BaseTool 欄位
        "on_validation_error": describe_error_handler(getattr(tool, "handle_validation_error", None)),  # 動態取值：BaseTool 欄位
        "used_by": used_by,
        "missing": None,
    }


def tool_facts(catalog: Iterable[Any], bound: Mapping[str, Any],
               nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """tool 目錄 ∪ 圖上綁的 ∪ 節點引用的，依名稱排序。"""
    by_name: dict[str, Any] = {}
    for tool in catalog:
        by_name[str(getattr(tool, "name"))] = tool  # 動態取值：BaseTool.name
    for name, tool in bound.items():
        by_name.setdefault(name, tool)
    referenced = {t for n in nodes for t in n["tools"]}
    names = sorted(set(by_name) | referenced)
    return [
        tool_fact(name, by_name.get(name),
                  [n["id"] for n in nodes if name in n["tools"]])
        for name in names
    ]


def undeclared_tools(tools: list[dict[str, Any]]) -> list[str]:
    return [t["name"] for t in tools if not t["declared"]]


def effect_label(tool: dict[str, Any]) -> str:
    if not tool["declared"]:
        return UNDECLARED
    return str(tool["effect"]).upper() + ("+idem" if tool["idempotent"] else "")
