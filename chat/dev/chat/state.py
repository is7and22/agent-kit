"""共用 ChatState schema：IntentRouter 主圖與所有 flow subgraph 共用。

欄位：
    messages:    對話訊息（`add_messages` reducer 自動合併）
    intent:      這一輪的意圖分類結果（`classify_intent` 節點寫入）
    confidence:  意圖分類信心分數
    active_flow: 進行中的多輪表單 flow 名稱（如 "create_record"）。非 None 時
                 IntentRouter 跳過分類，直接路由回該 flow（active loop）。
    form_slots:  進行中表單的欄位值，命名空間化的一個 dict，**不平鋪**成頂層欄位。
                 checkpointer 只追蹤父圖 `StateGraph(ChatState)` 宣告過的 channel：
                 subgraph 自己的 TypedDict 欄位在回到父圖後就消失，下一輪重新進
                 subgraph 時讀到的是預設值。active loop 重入（缺欄位問一句、結束這輪、
                 下一則靠 active_flow 回到同一個 flow）要能運作，欄位值就必須是父圖
                 schema 的一部分；收成一個 dict 則避免各 flow 污染共用 schema。
    intercepted_reply: `TurnInterceptor` 觸發時要回的話（見 `dev.chat.turn_interceptor`）。
                 這是 router 路由用的機制欄位，所以放頂層而不是 `form_slots`。
    user_id:     真實使用者 id，跟 `thread_id` 分開（同一個人可能有多個 thread）。
                 節點函式只收得到 state、讀不到 config，所以除了 `configurable`
                 也放進初始 state。型別是 Optional：必填與否由 API 層決定，機制層
                 只負責「有給就往下傳」。
    thread_id:   對話鍵。原本只是 checkpointer 的定址鍵（在 config 裡），節點需要
                 把紀錄綁到某一次對話時讀不到，所以同樣放進 state。
    tenant_id:   租戶 id。理由同 `user_id`：寫入下游紀錄時需要歸屬到哪個租戶。
    thread_turns: 整段對話問過幾題，`dev.chat.thread_context` 的整段上限用。存在外層 state 才跨輪保留；
                 沒掛整段上限時一直是 None。
"""
from __future__ import annotations

from typing import Annotated

from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from dev.chat.declare import Checkpoint, implements


@implements(Checkpoint.STATE_MANAGEMENT)
class ChatState(TypedDict):
    messages:    Annotated[list, add_messages]
    intent:      str
    confidence:  float
    active_flow: str | None
    form_slots: dict | None
    intercepted_reply: str | None
    user_id: str | None
    thread_id: str | None
    tenant_id: str | None
    # 這一輪有沒有使用者輸入：**由入口層明說**，不由節點從 messages 推。
    #
    # 用「messages 裡有沒有 HumanMessage」推的話，帶著舊對話回來的 thread 會讓
    # 「agent 主動開場」的判斷失效。入口層（`astream_events`）本來就知道用戶端送的
    # 是空的 `run({})` 還是帶訊息；呼叫方已經知道的事，不要讓被呼叫方去猜。
    agent_initiated: bool | None

    # 用戶端宣告的「使用者現在在看什麼」，AG-UI 的 `context` 陣列原樣帶進來。
    #
    # 進 state 而不是 config：節點函式只收得到 state。
    #
    # 這是**不可信的輸入**：裡面的識別碼可以描述「他在看什麼」，不得決定「可以讀
    # 什麼」。取資料一律用已驗證的身分（`tenant_id`／`user_id`）。結構上的保證是
    # 渲染它的 `render_client_context()` 是純函式，沒有辦法拿那些 id 去查東西
    # （見 `dev.chat.client_context`）。
    client_context: list | None

    # 用戶端宣告的**它自己能執行的工具**，AG-UI 的 `tools` 陣列原樣帶進來。
    #
    # 形狀是 `[{name, description, parameters}]`（JSON Schema），由前端的
    # `useFrontendTool()` 宣告，例如「捲到某一格」「重新產生某一格」。
    #
    # 伺服器側工具由 `ToolNode` 執行，執行完回到 agent 節點繼續同一輪。用戶端工具
    # 伺服器執行不了，所以流程是：LLM 要求呼叫 → 這一輪**結束**，呼叫送給用戶端；
    # 用戶端執行完 → **新的一輪** run，結果在訊息列裡回來。丟給 `ToolNode` 會得到
    # 「找不到工具」，或更糟的靜默空結果，而 LLM 會據此編造。路由見 `flow_builders`。
    client_tools: list | None

    # 已經由使用者**確認過**的用戶端工具呼叫 id（見 `dev.chat.confirm_gate`）。
    #
    # 用 id 而不是一個布林「這一輪已確認」：同一則 AIMessage 可以帶多個呼叫，使用者
    # 可能只同意其中一個。布林擋不住「確認了 A 而 B 也跟著過去」。
    confirmed_client_tool_call_ids: list | None

    # 已經送給用戶端的用戶端工具呼叫 id，跨輪保留：**一個呼叫在一段對話裡最多送一次**。
    #
    # flow 的 `on_chain_end` 輸出帶著整段對話的 messages，上一輪送過的呼叫下一輪又會
    # 出現在裡面。只由 `IntentRouter._stream` 在一輪結束時寫入，節點不讀也不寫。
    sent_client_tool_call_ids: list | None

    # 整段對話問過幾題（`dev.chat.thread_context.ThreadTurnLimit`）。放外層 state：子圖的 state 每輪從頭算
    thread_turns: int | None
    # 這一輪撞到整段上限沒有。上限節點每輪都寫，路由只看這一輪的值
    thread_limit_hit: bool | None
