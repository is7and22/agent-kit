# dev-chat

LangGraph 對話 agent 的共用機制層：AG-UI 端點與事件轉換、interrupt 與 resume、
意圖路由、flow 建構器、節點宣告、唯讀的對話歷史、thread_id 命名空間。

## 注入什麼

本套件不自己取外部資源，不讀環境變數，也不依賴任何追蹤套件。

| 接縫 | 呼叫端給 |
|---|---|
| `IntentRouter(...)` | `flows`、`default_flow`、`checkpointer`（必填）、`intent_classifier`、`callbacks` |
| `build_copilot_router(...)` | `get_agent`、`verify_token`、`agent_id`、`get_checkpointer`、`callbacks` |
| `LLMIntentClassifier(...)` | `llm` |

- `verify_token(request)` 驗不過自己丟 `HTTPException(401)`，驗過回 `{"tenant_id", "user_id", "user_token"}`。`dev.infra.security.JwtVerifier.verify_bearer` 是現成的一種
- `callbacks` 是 LangChain callback handler 的序列，原樣放進每一輪 graph 的 config。建構時給的在前，單次請求給的在後
- checkpointer 的鍵由 `namespaced_thread_id(agent, tenant, user, client_thread_id)` 組出：`{agent}:{tenant}:{user}:{sha256(client_thread_id)[:16]}`。前端給的 threadId 只當不透明的鍵，前端說不出別人的 thread 名。這個格式是相容性契約，改了既有對話就讀不到

## 最小用法

```python
from fastapi import FastAPI
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from dev.chat import ChatState, IntentRouter, build_copilot_router
from dev.chat.declare import Checkpoint, implements, text_reply_node


@text_reply_node
@implements(Checkpoint.STATE_MANAGEMENT)
async def echo(state: ChatState) -> dict:
    return {"messages": [AIMessage(content=f"echo: {state['messages'][-1].content}")]}


builder = StateGraph(ChatState)
builder.add_node("echo", echo)
builder.add_edge(START, "echo")
builder.add_edge("echo", END)

app = FastAPI()
app.state.agent = IntentRouter(
    flows={"echo": builder.compile()},
    default_flow="echo",
    checkpointer=MemorySaver(),
)
app.include_router(
    build_copilot_router(
        get_agent=lambda r: r.app.state.agent,
        verify_token=lambda r: {"tenant_id": "t", "user_id": "u", "user_token": ""},  # 換成真的驗證
        agent_id="assistant",
        callbacks=[],  # 例：追蹤的 CallbackHandler
    ),
    prefix="/agui",
)
```

interrupt 與 resume 的完整走法見 repo 根目錄 `tests/test_e2e_interrupt_resume.py`。

## 相依

`uv tree` 裡會看到 `opentelemetry-api`：它是 FastAPI 0.143 起的硬相依，只有 API、沒有 SDK。本套件不 import 它，也不帶 `opentelemetry-sdk` 或 `langfuse`（`tests/test_dependency_tree.py` 守）。
