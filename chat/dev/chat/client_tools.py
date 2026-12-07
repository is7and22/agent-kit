"""用戶端宣告的工具：伺服器只轉述，不執行。

## 流程：這一輪結束，下一輪帶結果回來

前端用 `useFrontendTool()` 宣告它能做的動作（捲到某一格、重新產生、讀內容等），
AG-UI 的 run 請求把宣告放在 `tools` 陣列。

```
LLM 要求呼叫 scroll_to_field  →  這一輪**結束**，呼叫送給用戶端
用戶端執行（真的捲動）        →  **新的一輪** run，結果在訊息列裡
```

CopilotKit 的用戶端會在本地跑 handler、把 `{role: 'tool', toolCallId, content}`
加進訊息列，然後再呼叫一次 `runAgent`。所以是新的一輪，不是同一條串流。

## 不能丟給 `ToolNode`

`ToolNode` 會去找同名的 Python 實作，用戶端工具沒有實作。結果是拋「找不到工具」，
或更糟，靜默回空結果而 LLM 據此編造答案。所以 agent 節點之後的路由要分兩種呼叫：
伺服器的進 `ToolNode`，用戶端的直接 END。

## 這些宣告是不可信輸入

與 `client_context` 同一條線：形狀由用戶端決定，一律容錯而不是拋例外。名字會進
LLM 的工具清單，所以過濾掉空名字與非 dict，那些在 `bind_tools` 會失敗。

宣告**不是權限**：用戶端說它能做什麼，不等於它被允許做什麼。真正的守衛在那個
動作實際打的 API 上。這一層只負責讓 LLM 知道有這些動作可用。
"""
from __future__ import annotations

from collections.abc import Iterable


def parse_client_tools(raw: list | None) -> list[dict]:
    """把 AG-UI 的 `tools` 陣列正規化成 `bind_tools` 吃得下的形狀。

    回傳 `[{"name", "description", "parameters"}]`，形狀不對的項目直接跳過。
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        params = item.get("parameters")
        out.append({
            "name": name,
            "description": item.get("description") or "",
            # 沒有參數的工具也合法（例如純觸發）。給一個空 object schema，
            # 不要給 None——部分 provider 的 `bind_tools` 對 None 會炸。
            "parameters": params if isinstance(params, dict) else {"type": "object", "properties": {}},
        })
    return out


def client_tool_names(raw: list | None) -> set[str]:
    """用戶端工具的名字集合，路由用它分辨「這個呼叫該給誰」。"""
    return {t["name"] for t in parse_client_tools(raw)}


def split_tool_calls(tool_calls: Iterable[object] | None, client_names: set[str]) -> tuple[list, list]:
    """把一則 AIMessage 的 tool_calls 分成（用戶端的、伺服器的）。

    **同一則訊息裡可能兩種都有。** LLM 不知道誰執行它們。把整則訊息往其中一邊送，
    另一邊的呼叫就消失了，LLM 下一輪會等一個永遠不來的結果。
    """
    client: list = []
    server: list = []
    for call in (tool_calls or []):
        name = call.get("name") if isinstance(call, dict) else getattr(call, "name", None)  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
        (client if name in client_names else server).append(call)
    return client, server


def answered_tool_call_ids(messages) -> set:
    """訊息列裡**已經有結果**的工具呼叫 id，用來在注入用戶端工具結果時去重。

    用戶端每一輪會把**累積的**工具結果一起送上來，而伺服器這側的 checkpointer
    已經有歷史。不去重的話，同一筆結果會第二次出現，卡在另一則 AIMessage 與它
    自己的結果之間：

        AIMessage    edit_field    id=A
        ToolMessage  tool_call_id=A
        AIMessage    edit_field    id=B
        ToolMessage  tool_call_id=A   ← 重複且位置錯
        ToolMessage  tool_call_id=B

    provider 會回 400 並指名 `A`，看起來像 `A` 漏了結果，實際是多了一份。錯的
    歷史一旦進了 checkpoint，整條 thread 之後每次呼叫都會失敗。

    送出那側（`IntentRouter._stream` 的 `sent_client_calls`）也依 id 去重。
    工具呼叫往返的兩個方向都以 `tool_call_id` 為同一性的依據；收回這側漏掉的
    後果比送出那側嚴重得多。
    """
    return {
        tid for m in (messages or [])
        if (tid := getattr(m, "tool_call_id", None))  # 動態取值：LangChain 的 message／tool_call 可能是 dict 或物件
    }
