"""LangGraph 對話 agent 的共用機制層。

只放機制，不放領域內容。判準：新項目只寫 flows、tools、prompts、intents 設定與
組裝，其餘不必寫、也不必改這一層。所以業務名詞、特定 prompt 文字、特定
intent／flow 名稱都不屬於這裡，只能由組裝處以參數傳進來。

## 注入

這一層不自己取任何外部資源，也不依賴任何追蹤套件：

| 接縫 | 注入什麼 |
|---|---|
| `IntentRouter(...)` | `checkpointer`（必填）、`intent_classifier`、`callbacks` |
| `IntentRouter.astream_events(...)` 等 | 單次請求的 `callbacks`，接在建構時的後面 |
| `LLMIntentClassifier(...)` | `llm`（必填） |
| `build_copilot_router(...)` | `get_agent`、`verify_token`、`get_checkpointer`、`callbacks` |

必填的在建構時就驗證，設定錯誤在啟動時失敗，不是等到第一次送訊息。沒有
「不傳就自己去拿」的預設值。

## 模組

- `agui`：AG-UI 端點與事件轉換、`namespaced_thread_id`
- `intent_router`：分類 → flow 路由、事件映射、interrupt 與 resume
- `flow_builders`：可重用的 subgraph（ReAct 迴圈、固定回覆）
- `open_exit`：Routing 的開放出口（分流認不出的問題由模型從唯讀工具挑著答，先過後段檢查才送出）
- `state`：跨 flow 共用的 `ChatState`
- `thread_context`：外層圖的上下文管理（輪與輪之間的對話摘要、整段對話上限）；同一輪裡只改送出內容的裁剪掛在子圖，見 `react_loop`
- `history`：唯讀的對話歷史
- `intent_classifier`：意圖分類器介面與實作
- `turn_interceptor`、`form_escape`、`confirm_gate`、`client_context`、`client_tools`：
  每輪攔截、表單逃生、客戶端工具確認閘門、客戶端畫面狀態與工具
- `record`、`record_admin`、`turn_timing`：每一輪寫對話紀錄、使用者的回饋與查詢端點、管理端讀紀錄端點、
  每一輪的節點耗時與模型用量
- `span_fields`：節點、模型呼叫、檢索 span 的判斷欄位（排隊、結果、第一個字、關聯編號），經項目注入的 sink 寫上 span
- `record_part`：agent 交給紀錄的那一部分（遮蔽後的問題、回答、工具呼叫明細、角色、自訂明細、記不記）
- `citation`：交出回答前的引用查核節點（依據要在這次執行取到的來源裡找得到）
- `attachments`：使用者訊息帶的附檔，節點用 `current_attachments()` 取
- `declare`：節點宣告（`@implements`、`@domain_tool`、`@text_reply_node`、`@llm_reply_node`）
"""

from dev.chat.agui import AguiAgent, build_copilot_router, extract_resume, namespaced_thread_id, to_agui_events
from dev.chat.intent_router import IntentRouter
from dev.chat.state import ChatState
from dev.chat.thread_context import ThreadContext, ThreadTurnLimit

__all__ = [
    "AguiAgent",
    "ChatState",
    "IntentRouter",
    "ThreadContext",
    "ThreadTurnLimit",
    "build_copilot_router",
    "extract_resume",
    "namespaced_thread_id",
    "to_agui_events",
]
