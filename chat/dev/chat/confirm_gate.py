"""寫入類用戶端工具的確認閘門。

## 要解決的問題

用戶端工具的執行者是前端，有些會寫入使用者的資料。那種動作不該由模型自己決定
就發生，要先出一張卡片讓人確認。

## 為什麼擋在發送層，不只擋在路由

`_stream` 在 `on_chain_end` 看到帶 tool_calls 的 AIMessage 就發 `client_tool_call`
事件，與路由無關：路由決定圖接下來跑哪個節點，而事件早就在線上了。只把那一輪
路由到閘門節點，擋不住發送。所以是兩半一起：

| 這一半 | 做什麼 |
|---|---|
| 閘門節點（router 層） | `interrupt()` 出卡片，並靠 checkpoint 持久（關掉分頁再回來還在） |
| 發送層的政策檢查 | 壓住那個 `client_tool_call` 事件，確認後才發 |

少了前者沒有卡片也沒有持久化；少了後者卡片出來了而工具已經執行完。

## 為什麼預設是「要確認」

前端新增一個工具時，若預設不確認，忘了加進白名單就是靜默放行；反過來最糟是多問
一次。預設值要選後果最小的那個，所以政策是白名單（`client_tools_without_confirm`），
不是黑名單。

## 政策由組裝根傳入，不是節點的性質

「哪些動作要確認」是 agent 的政策。做成節點 marker 會散在各處，而同一個工具在
不同 agent 底下可能有不同答案。
"""
from __future__ import annotations

from typing import Any
from collections.abc import Iterable

# router 層閘門節點的名字。router 自己建這個節點，所以名字由這裡定，
# 不必靠 marker 去收集。
CONFIRM_GATE_NODE = "confirm_client_tool_calls"

# interrupt payload 的自我描述外殼型別。前端靠它分辨這是哪一種卡片。
CONFIRM_CARD_TYPE = "confirm_client_actions"


def _call_field(call: Any, key: str) -> Any:
    if isinstance(call, dict):
        return call.get(key)
    return getattr(call, key, None)


def client_calls_of(message: object, client_names: Iterable[str]) -> list[dict]:
    """一則 AIMessage 裡屬於用戶端的工具呼叫，正規化成 dict。"""
    names = set(client_names or ())
    out: list[dict] = []
    for call in (getattr(message, "tool_calls", None) or []):  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
        name = _call_field(call, "name")
        if name not in names:
            continue
        out.append({
            "id": _call_field(call, "id"),
            "name": name,
            "args": _call_field(call, "args") or {},
        })
    return out


def needs_confirm(name: str | None, without_confirm: Iterable[str] | None) -> bool:
    """這個工具要不要先確認。

    **預設要。** `without_confirm` 是白名單；沒列進去的一律要確認，
    包含 `None`（政策沒設定時不是「全部放行」，是「全部都要確認」）。
    """
    return name not in set(without_confirm or ())


def pending_confirmations(
    messages: list,
    client_names: Iterable[str],
    without_confirm: Iterable[str] | None,
    *,
    already_confirmed: Iterable[str] | None = None,
) -> list[dict]:
    """最後一則 AIMessage 裡「還需要確認」的用戶端呼叫。

    只看最後一則：用戶端工具的呼叫會讓那一輪結束，所以要確認的一定是最新的那則。
    往前翻會把歷史上早就執行過的呼叫又攔一次。
    """
    confirmed = set(already_confirmed or ())
    last_ai = None
    for msg in reversed(messages or []):
        if msg.__class__.__name__ == "AIMessage":
            last_ai = msg
            break
    if last_ai is None:
        return []
    return [
        c for c in client_calls_of(last_ai, client_names)
        if needs_confirm(c["name"], without_confirm) and c["id"] not in confirmed
    ]


def confirm_card_payload(calls: list[dict], *, field_titles: dict | None = None) -> dict:
    """卡片要說清楚三件事：**改哪一格、改成什麼、確認或取消。**

    「改哪一格」用欄位標題而不是 `fieldKey`，使用者沒見過內部 key。拿不到標題時
    退回 key，不退回空字串：寧可難看，也不要空白的卡片。
    """
    titles = field_titles or {}
    actions = []
    for c in calls:
        args = c.get("args") or {}
        key = args.get("fieldKey")
        actions.append({
            "id": c["id"],
            "tool": c["name"],
            "fieldKey": key,
            "fieldTitle": titles.get(key) or key,
            # 「改成什麼」：改寫有指示，重新生成沒有（那就是「重新產生一份」）。
            "instruction": args.get("instruction"),
            "args": args,
        })
    return {"type": CONFIRM_CARD_TYPE, "payload": {"actions": actions}}


def read_decision(decision: object) -> bool:
    """解讀 resume 傳回來的值。

    **預設否。** 形狀不認得時一律當成「沒有確認」。錯誤方向不對稱：誤判成確認
    會讓寫入在沒有人同意時發生。
    """
    if isinstance(decision, dict):
        return bool(decision.get("confirmed"))
    return False
