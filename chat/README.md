# dev-chat

LangGraph 對話 agent 的共用機制層：AG-UI 端點與事件轉換、interrupt 與 resume、
意圖路由、flow 建構器、節點宣告、唯讀的對話歷史、thread_id 命名空間。

## 注入什麼

本套件不自己取外部資源，不讀環境變數，也不依賴任何追蹤套件。

| 接縫 | 呼叫端給 |
|---|---|
| `IntentRouter(...)` | `flows`、`default_flow`、`checkpointer`（必填）、`intent_classifier`、`callbacks` |
| `build_copilot_router(...)` | `get_agent`、`verify_token`、`agent_id`、`get_checkpointer`、`callbacks` |
| `record_turns(...)`、`build_record_router(...)` | `dev.record.RecordStore`（`store(request)`）、`verify_token`、`version`、`trace_id_of`、選填的 `entry_of`，見「對話紀錄與訊號」 |
| `build_record_admin_router(...)` | `store`（`dev.record.RecordAdminStore`）、`verify_token`、`agent_ids`、`scope_of`（誰看得到哪些租戶）、選填的 `trace_links`、`trace_retention_days`、`evidence_changed`、`evidence_changed_timeout`，見「管理端讀紀錄」 |
| `LLMIntentClassifier(...)` | `llm`（要有 `with_config`：trace 靠它帶 kit 提示詞 `chat.intent_classifier` 的指紋） |
| `build_react_subgraph(...)` | `llm`、`tools`、`system_prompt`（字串，或 `dev.prompts` 載入的提示詞；後者 trace 帶 `prompt.name`、`prompt.sha`）、選填的 `middleware`（LangChain middleware，原樣掛上，見「ReAct 迴圈：create_agent 與 middleware」） |
| `build_react_open_exit(...)` | 同上，加必填的 `after`（後段節點）；`tools` 每個都要宣告唯讀，見「Routing 的開放出口」 |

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

## Routing 的開放出口

用 `IntentRouter` 的 agent，已知用途走固定流程。分流認不出的問題（一句問兩件事、不在已知用途內）可以接一個開放出口：由模型從唯讀工具裡自己挑著答。出口做成共用元件 `dev.chat.open_exit.build_react_open_exit`，接在 `default_flow`：

```python
from dev.chat.open_exit import build_react_open_exit

open_exit = build_react_open_exit(
    llm=llm,
    tools=[lookup],                         # 每個都要宣告唯讀
    system_prompt=load_prompt("open_exit.system", PROMPTS),
    after=[("redact", redact), ("cite", check_citations)],   # 必填，依序跑
)
router = IntentRouter(
    flows={"create_record": create_flow, "open": open_exit},
    default_flow="open",
    intent_classifier=classifier,
    checkpointer=checkpointer,
)
```

圖的形狀：`model ⇄ tools`（create_agent 的迴圈，掛了 middleware 會多出 middleware 的節點），迴圈結束後依序跑 `after` 的節點，最後 `exit_reply` 送出，再到結束。回覆白名單只認節點名、跨 flow 取聯集，ReAct 子圖的模型節點也叫 `model`；出口的模型呼叫帶 LangGraph 的 `nostream` 標籤，串流一律不送帶這個標籤的 token，同名也不會漏。`IntentRouter` 建構時擋出口的 `exit_reply` 與別的 flow 的回覆節點同名，也擋 `after` 的節點與迴圈的節點同名。

### 何時用

agent 已有分流、固定流程只涵蓋已知用途，而使用者常問流程外的問題，又有現成的唯讀查詢工具可以回答。出口是可選的：不接就是沒有出口，認不出的問題照舊走你給的 `default_flow`。

回答一定要有依據的 agent 可以不用，例如每句都要對得到來源、答錯有實際代價。出口的回答由模型自己挑工具湊，可預期的程度比固定流程低。

### 三個條件

1. 工具只能唯讀。建構時逐一看工具的宣告：本 kit 的 `@domain_tool(effect=Effect.READ)`（`metadata["effect"] == "read"`），或 MCP 工具的 `readOnlyHint: true`（`langchain-mcp-adapters` 放在 `metadata["readOnlyHint"]`）。沒宣告、宣告不是唯讀、兩種宣告互相矛盾，一律丟 `NotReadOnlyToolError`，訊息列出是哪幾個工具、該怎麼改。只看宣告，不看名稱或描述：叫 `get_*` 的工具照樣可能寫入。用戶端宣告的工具（`client_tools`）出口不綁，它們在建構時驗不到；模型照歷史喊出的未綁定呼叫會從回覆拿掉。宣告只保證有宣告，不保證宣告為真（見 `dev.chat.declare` 的「邊界」）
2. 回答先過後段檢查才送出。`after` 必填、沒有預設；真的不要後段檢查寫 `after=()`，讓讀程式的人看得到這個決定。後段節點要改回答，回傳同一個 `id` 的 `AIMessage`（`add_messages` 依 id 取代）。另加一則會讓原文留在對話歷史，`exit_reply` 發現就丟錯。送給使用者的是後段跑完後最後一則 `AIMessage`
3. 紀錄看得出這一輪走了出口。出口的 `model` 是圖節點，照核心既有路徑出現在 `STEP_*` 事件與紀錄的 `timing.nodes`（`<flow>/model`）；它帶開放出口宣告，`build_manifest` 寫成該節點的 `metadata.open_exit: true`（見 `manifest/README.md`）

### 不串流的理由

出口的模型 token 不串給使用者（模型呼叫帶 `nostream` 標籤，撞到上限時的收尾呼叫也一樣）。使用者收到的是後段節點處理過的完整回答，由出口自帶的 `exit_reply`（`@text_reply_node`）一次送出，content block 只送文字。串流的話，使用者在後段檢查跑之前就收到原文：遮蔽、引用檢查改得到 state 與紀錄，改不到已經送出去的字。等待期間的進度由步驟事件提供。

所以後段節點不得自己宣告成回覆節點（`@text_reply_node`、`@llm_reply_node`），建構時會擋：那會讓使用者收到兩份，或收到未經檢查的原文。

## ReAct 迴圈：create_agent 與 middleware

`build_react_subgraph` 與 `build_react_open_exit` 的迴圈用 LangChain 的 `create_agent` 組，kit 自己的迴圈行為做成一個 middleware（`kit_loop`，`dev.chat.react_loop`）掛在最外層。呼叫端給的 `middleware=` 原樣接在它後面，kit 不設預設值：不給就沒有呼叫上限、也不裁剪上下文。

### 跟直接用 create_agent 差在哪

| 行為 | 直接用 `create_agent` | kit 的迴圈 |
|---|---|---|
| 系統提示詞 | 建構時固定一份 | 每輪重組：提示詞加 `client_context` 的內容；歷史第一則已是系統訊息就不加 |
| 用戶端宣告的工具 | 沒有 | 子圖每輪從 state 的 `client_tools` 重新綁；開放出口不綁 |
| 一次回覆同時有伺服器工具與用戶端工具 | 都送 `tools` 節點 | 先跑伺服器工具；只剩用戶端工具時結束這一輪，交給前端執行 |
| 模型喊了沒綁的工具 | 送 `tools` 節點，回錯誤訊息給模型 | 開放出口從回覆拿掉（含 content block 裡的） |
| 上限 middleware 撞到（`exit_behavior="end"`） | 回一則英文的假回覆就結束 | 拿掉那則，用已有的工具結果做一次不綁工具的收尾呼叫，見下 |
| 串流 | 模型節點的 token 都會出去 | 子圖照 `@llm_reply_node` 串流；開放出口不串流 |
| Prompt trace | 沒有 | 模型呼叫帶 `prompt.name`、`prompt.sha` |

### 掛上限與裁剪

```python
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware

flow = build_react_subgraph(
    llm=llm, tools=tools, system_prompt=prompt,
    middleware=[
        ModelCallLimitMiddleware(run_limit=5),                          # 一輪最多 5 次帶工具的模型呼叫
        ToolCallLimitMiddleware(tool_name="search", run_limit=3),       # 單一工具一輪最多 3 次
    ],
)
```

兩種設定在 flow 子圖裡不報錯、只會靜默失效，建構時直接擋（`ValueError`，訊息指向外層的掛法）：

- 上限的 `thread_limit`：計數放在迴圈自己的 state，子圖跨輪不留，每輪都從 0 算。同一輪用 `run_limit`；整段對話的上限掛外層，見下節
- `SummarizationMiddleware`：它換掉前文的刪除傳不到外層圖，外層的對話歷史只會多一則英文摘要。對話摘要掛外層，見下節

- 只有 `ModelCallLimitMiddleware`、`ToolCallLimitMiddleware`（含子類）撞到上限時才收尾：kit 替它們塞的假回覆打標記，收尾只認這個標記。呼叫端別的 middleware 自己產生的回覆（擋輸入的拒絕、遮蔽過的回答）原樣留著
- 撞到上限不丟錯、不中斷：迴圈結束，kit 拿已有的工具結果再呼叫一次模型（不綁工具）產生回答。上限只計迴圈裡帶工具的呼叫，收尾那次另計，耗時與 token 記在 `<flow>/kit_loop.after_agent`。子圖的收尾回答照一般串流；開放出口的收尾回答一樣先跑 `after` 再送
- LangChain 塞的英文假回覆不送給使用者、不進回答、也不留在對話歷史
- 這一輪的 `outcome` 記 `limit_reached`；哪一個上限看 `STEP_FINISHED.metadata.effect` 落在哪個節點（例：`<flow>/ModelCallLimitMiddleware.before_model`），紀錄的 `timing.nodes[].effect` 同一份
- `ToolCallLimitMiddleware` 的 `exit_behavior="continue"` 擋的是單一工具：迴圈繼續，那個節點記 `tool_limited`
- 收尾呼叫失敗照一般錯誤處理，不重試
- middleware 不得取名 `kit_loop`、`kit_sent_context`，建構時擋

### 上下文管理分兩層

| 層 | 放什麼 | 改不改存起來的對話 | 例 |
|---|---|---|---|
| 外層（對話狀態所在的那一層） | 輪與輪之間的對話摘要、整段對話上限 | 改：摘要換掉較早的前文，存回外層的對話。這是唯一改存起來的對話的地方 | 40 輪的長對話：第 N 輪前文到門檻，較早的幾十則換成一則摘要，之後每輪送給模型的前文都是「摘要＋最近幾則＋這一輪」；問到第 201 題撞整段上限，回項目給的那一句 |
| 子圖（同一輪的 ReAct 迴圈） | 只改這次送給模型的內容的裁剪 | 不改：checkpoint、紀錄的 `answers` 照原文 | 同一輪讀 6 份資料：第 7 次模型呼叫時，前 5 份的工具結果換成替換字樣再送出，最新一份照原文；存起來的 6 份工具結果都是原文 |

外層用 `dev.chat.thread_context`：

```python
from langchain.agents.middleware import SummarizationMiddleware
from dev.chat import IntentRouter, ThreadContext, ThreadTurnLimit

context = ThreadContext(
    summarization=SummarizationMiddleware(model=llm, trigger=("tokens", 4000), keep=("messages", 20)),
    turn_limit=ThreadTurnLimit(max_turns=200, reply="這段對話太長了，請開一段新的對話"),
)
router = IntentRouter(flows=..., default_flow=..., checkpointer=..., thread_context=context)

# 自組的外層圖：state 要有 messages 與 thread_turns（ChatState 都有），自己接 START
entry = context.add_to(builder, then="first_node")
builder.add_edge(START, entry)
```

- 每一輪最先跑：整段上限（`ThreadTurnLimit.before_agent`）→ 對話摘要（`SummarizationMiddleware.before_agent`）→ 原本的入口。節點名是 middleware 的形狀，manifest 與 graphdoc 當框架節點
- 摘要的參數照 LangChain `SummarizationMiddleware` 的。只摘這一輪之前的對話：這一輪從最後一則使用者訊息算起，原樣接在後面，剛問的題不會被摘掉。`trigger` 也只算這一輪之前的對話
- 整段上限的路由 `route_after_thread_turn_limit` 是框架路由，標籤檔不必宣告
- 摘要訊息的身分是使用者訊息（LangChain 的做法），`ThreadHistoryReader` 不把它送給前端
- 重新載入時，摘要之前的訊息不會回到畫面
- 整段上限的計數存在外層 state 的 `thread_turns`，跨輪保留。只算使用者送出的提問：沒有使用者訊息的 run（進頁開場 `run({})`、前端工具帶結果回來、interrupt 之後的 resume）不計數也不擋。撞到時不丟錯：回 `reply`，這一輪不進子圖，`outcome` 記 `limit_reached`；結果是 `thread_limit_reached`（落在 `ThreadTurnLimit.before_agent`，領域層「這段對話已到上限」），跟單輪上限的 `limit_reached`（「查到上限，用手上的資料回答」）分開
- 摘要真的換掉前文時，那一步記 `context_trimmed`，領域層出現「前文太長，已精簡」；沒摘要不出現
- kit 不設預設的上限與門檻：`max_turns`、`reply`、摘要的 `trigger` 都由項目給

子圖掛只改送出內容的 middleware，例 LangChain 的 context editing：

```python
from langchain.agents.middleware import ClearToolUsesEdit, ContextEditingMiddleware

flow = build_react_subgraph(
    llm=llm, tools=tools, system_prompt=prompt,
    middleware=[ContextEditingMiddleware(edits=[ClearToolUsesEdit(trigger=30000, keep=3)])],
)
```

自己寫的也行：`wrap_model_call` 裡只用 `request.override(messages=...)` 換送出的內容，不回 state 更新。
kit 在最內層比對送出的訊息與 state 的訊息，有被換掉或拿掉的就把模型節點這一步記成 `context_trimmed`
（`<flow>/model`，同一輪只記第一次），領域層在模型節點的標籤後面接「前文太長，已精簡」；只多送訊息不算。
任何換掉送出內容的修改都算，例如只遮個資的 `wrap_model_call` 也會記成這一句。

### 每一層看到什麼

| 層 | 看到什麼 | 從哪裡讀 |
|---|---|---|
| 領域層（給使用者與營運） | 項目節點的標籤；工具呼叫寫「工具的領域名稱：對象」；middleware 真的起作用時一句結果（「查到上限，用手上的資料回答」；外層摘要或子圖的裁剪是「前文太長，已精簡」）。沒起作用的 middleware 節點不出現 | `dev.manifest.domain_lines(manifest, steps)`，規則見 `manifest/README.md` |
| 技術層（給開發） | 節點 id、middleware 原名（`ModelCallLimitMiddleware.before_model`）、耗時、token | `STEP_*` 事件、紀錄的 `timing.nodes`、`dev.trace` |

工具的領域名稱寫在節點標籤檔的 `[tools]`；圖上的工具沒寫，`graphdoc --require-declared` 擋。

## 續跑的保證

v0.2 起，`build_copilot_router` 對帶 `resume[]` 的請求一律做下面的檢查，不能關。各項的測試在 repo 根目錄 `tests/test_resume_guard.py`。

1. **resume 要對上正在等的卡片。** 收到的 interruptId 集合要剛好等於 `IntentRouter.pending_interrupts(thread_id)` 回的集合。對不上時送 `RUN_STARTED`、`RUN_ERROR`（`RESUME_REJECTED_MESSAGE`）就結束，不續跑。以下都算對不上：舊卡片的 id、這段對話沒有在等卡片、agent 沒有 `pending_interrupts`
2. **卡片續跑後出錯就作廢。** 續跑之後節點丟例外，那張卡片算已回答；再送同一個 id 會被拒，只能送新訊息重來
3. **同一段對話的 resume 一次一個。** 以命名空間化後的 thread_id 為鍵上鎖，從比對包到串流結束（含例外與斷線取消）。後到的請求等前一個跑完再比對，卡片那時已經處理過，所以被拒
4. **錯誤文字不外洩。** `RUN_ERROR.message` 一律是固定文字（`RUN_ERROR_MESSAGE`），例外原文只寫進 log
5. **只收頂層 `resume[]`。** v0.1 會讀 `forwardedProps.command.resume`，v0.2 拿掉了

**interruptId 的值格式改了。** `RUN_FINISHED.outcome.interrupts[].id` 從 v0.1 的 `int-` 加 12 碼 hex（每次隨機產生）改成 LangGraph 的 `Interrupt.id`（32 碼 hex）。欄位位置不變，前端照原樣回傳就好；解析或比對 `int-` 前綴的前端要改。

**限制：**

- 鎖只在單一行程內有效。多 worker 或多副本時，兩個 resume 落在不同行程就擋不住，要另外加跨行程的鎖（例如資料庫的 advisory lock）
- 確認和寫入放在同一個節點時，續跑到一半斷線取消，checkpoint 不會記下卡片已經回答過；重送同一個 id 會再跑一次那個節點。避開的方法：**確認節點只呼叫 `interrupt()`，寫入放在下一個節點**。確認節點跑完，卡片就不在 pending 裡了，斷線後重送會被拒

### 換錯誤文字：`error_message`

```python
def error_message(exc: BaseException) -> str | None:
    if isinstance(exc, ResumeRejected):
        return "這張卡片已經處理過了"
    return None  # 其餘用固定文字


build_copilot_router(..., error_message=error_message)
```

回字串就用它，回 `None` 用固定文字；這個函式自己丟例外時也退回固定文字。flow 裡丟的例外會先被 `IntentRouter` 接住，只剩訊息字串，所以這裡收到的是包了那個字串的 `RuntimeError`，原本的例外型別拿不到。要給使用者看特定文字，請在 flow 裡就把例外訊息寫成那段文字，再在這裡判斷要不要放行。`ResumeRejected` 從 `dev.chat.agui` import。

## 執行核心：串流、同步、MCP 共用一份

`dev.chat.core.run_turn` 跑一輪、產生 AG-UI 事件，紀錄也在這裡寫一次。三種入口只負責轉換：

| 入口 | 怎麼接 | 回什麼 |
|---|---|---|
| 串流 | `POST /agent/{id}/run`（既有） | SSE 事件流 |
| 同步 | `build_copilot_router(sync_endpoint=True)` 多掛 `POST /agent/{id}/invoke`，body 與 `/run` 相同 | `{threadId, runId, text, status, outcome, version, traceId, answerId, stepCount, interrupts, error}` |
| MCP | 在自己的 MCP 工具裡呼叫 `dev.chat.mcp_entry.run_mcp_turn` | `TurnResult`；帶 `progressToken` 時每個步驟送一則遞增的 `notifications/progress`，結束後不再送 |

```python
from dev.chat.core import Detail, RecordingConfig
from dev.record import AgentVersion

app.include_router(
    build_copilot_router(
        get_agent=lambda r: r.app.state.agent,
        verify_token=verify,
        agent_id="assistant",
        manifest=manifest,                          # dev.manifest.Manifest：STEP 事件、version
        recording=RecordingConfig(
            store=lambda r: r.app.state.record_store,
            version=AgentVersion(graph=GRAPH_VERSION, prompt=PROMPT_SHA),
            trace_id_of=current_trace_id,
        ),
        entry_of=lambda r: r.headers.get("x-entry"),          # 記進紀錄、交給 detail_of
        detail_of=lambda identity, entry: Detail.FULL if identity.get("role") == "operator" else Detail.STATUS,
        sync_endpoint=True,
    ),
    prefix="/agui",
)
```

- 參數都帶預設值，都不給時事件與以前完全相同
- `recording` 取代 `record_turns`：每一輪寫一筆回答，多記 manifest 的 `version`；入口沒給 `entry_of` 時分別是 `agui`、`sync`，MCP 由呼叫端在 `TurnRecording.entry` 給。兩個都接時核心會拆掉 `record_turns` 那層，只寫一筆
- `detail_of` 決定串流送多少 `ACTIVITY_SNAPSHOT`。沒給一律 `status`。入口用戶端改得了，判斷要看身分
- `IntentRouter` 有 `streams_steps = True`，核心會叫它多送 LangGraph `tasks` 串流的步驟；自己實作 `ChatAgent` 的不必改，只是沒有 STEP 事件
- `RUN_STARTED`、`STEP_STARTED`、`STEP_FINISHED`、`RUN_ERROR` 的額外欄位（`version`、`stepIndex`、耗時、token、`stepCount`、`traceId` 等）放在事件的 `metadata`：JS 的 `@ag-ui/client` 會剝掉事件上認不得的欄位，放事件本身到不了瀏覽器
- 事件欄位、分級與 outcome 的定義見 `manifest/README.md` 最後一節

MCP 的接法（本套件不 import `mcp`）：

```python
from dev.chat.core import TurnRecording
from dev.chat.mcp_entry import progress_from_context, run_mcp_turn

@server.tool()
async def ask(question: str, thread: str, ctx: Context) -> str:
    identity = verify(ctx)
    token, send = progress_from_context(ctx)
    result = await run_mcp_turn(
        agent, agent_id="assistant", identity=identity, client_thread_id=thread, message=question,
        manifest=manifest,
        recording=TurnRecording(store, VERSION, identity["role"], trace_id, "mcp"),
        progress_token=token, send_progress=send,
    )
    return result.text
```

`progress_from_context` 讀 `ctx.request_context.meta` 的 token：MCP Python SDK v2 的 meta 是 dict（鍵 `progress_token`），舊版是物件（屬性 `progressToken`），兩種都收。沒帶 token、或 Context 不在請求中，回 `(None, None)`，一則進度都不送。

### 使用者訊息的附檔：`current_attachments`

AG-UI 使用者訊息的 `content` 可以是字串，也可以是陣列。是陣列時，`text` 依序直接接起來當提問，`document` 收成附檔，節點自己取：

```python
from dev.chat.attachments import current_attachments

async def read_file(state):
    for a in current_attachments():      # 沒有附檔是空 tuple
        if a.kind == "data":
            text = await parse(base64.b64decode(a.value), a.mime_type, a.filename)
```

| 欄位 | 內容 |
|---|---|
| `kind`、`value` | `data`：base64 字串；`url`：網址；`file`：模型供應商發的檔案代號 |
| `mime_type` | `source.mimeType`。`data` 一定有，其餘可能是 `None` |
| `filename` | `metadata.filename`（協定沒有檔名欄位），沒有再看這一項上的 `filename`，都沒有是 `None` |
| `provider` | `file` 才有：代號是哪一家發的，可能是 `None` |

- 附檔不進提問、不進紀錄的 `question`、不進 graph state 與 checkpoint，也不會自動送進模型；要送由 agent 自己送
- 三個入口同一個取法。`/run`、`/invoke` 從 body 拆；MCP 由工具傳 `run_mcp_turn(attachments=[Attachment(...)])`，沒傳是空的；直接呼叫 `run_turn` 的放 `TurnInput.attachments`。手上是 content 陣列時用 `split_user_content` 拆成文字與附檔
- 只屬於帶它來的那一輪。續答、客戶端工具結果回來的那一輪拿到的是空的；`interrupt()` 續答時節點會從頭重跑，那時也取不到，所以中斷後還要用的東西先在前一個節點存進 state（存解析結果或檔案編號，不存 base64）
- 只傳檔、沒打字時提問是空字串，仍算使用者送出的一輪（`turn_kind` 是 `message`，不走 `entry_flow`），訊息列會多一則空的 `HumanMessage`。分流不呼叫分類器，走目前的 flow 或 `default_flow`；自己把 `messages` 送進模型的節點要先處理空訊息，有些供應商不收
- 圖片、聲音、影片不支援：略過並記 warning；整則只有這些、或陣列是空的回 422。`document` 缺 `source`、`value`，或 `data` 缺 `mimeType` 也回 422
- 內容、檔名、mimeType、網址都是客戶端給的，不可信。kit 不解碼、不限大小、不下載；抓 `url` 之前由 agent 檢查能不能連
- 正式環境的 loguru sink 設 `diagnose=False`：預設會在 traceback 印出變數值，節點解碼失敗時 log 會帶到附檔內容的開頭

## 對話紀錄與訊號

每一輪的回答、使用者回饋、系統訊號寫進 `dev-record`（表與查詢見 `record/README.md`）。`build_copilot_router` 的參數不變，接法是包 `get_agent`、多掛一條 router：

```python
from dev.chat.record import build_record_router, record_turns
from dev.record import AgentVersion

app.include_router(
    build_copilot_router(
        get_agent=record_turns(
            lambda r: r.app.state.agent,
            store=lambda r: r.app.state.record_store,
            version=AgentVersion(graph=GRAPH_VERSION, prompt=PROMPT_SHA),
            verify_token=verify,
            trace_id_of=current_trace_id,   # 取不到回 None
            entry_of=lambda r: r.headers.get("x-entry"),  # 選填：這一輪從哪個入口來
        ),
        verify_token=verify,
        agent_id="assistant",
    ),
    prefix="/agui",
)
app.include_router(
    build_record_router(store=lambda r: r.app.state.record_store, verify_token=verify, agent_ids=["assistant"]),
    prefix="/agui",
)
```

- 新接法改用上一節的 `recording`；`record_turns` 照舊可用
- 角色預設讀已驗身分的 `role`，別的位置用 `role_of=` 換。取不到角色（agent 也沒交）的那一輪不寫，記 error log
- 每一輪看到終結事件（`done`、`interrupt`、`error`）時先寫回答，再送 `CUSTOM` 事件 `answer_recorded`（`value={"answerId": ...}`），最後才送 `RUN_FINISHED`。前端拿 `answerId` 送回饋
- 寫入失敗不中斷對話，只記 error log、不送 `answer_recorded`。客戶端中途斷線的那一輪不寫
- `entry_of(request)` 給了，每筆回答記入口；沒給或丟例外就是空
- 每一輪另帶一個 `TurnTimingCollector`（`dev.chat.turn_timing`）進 graph 的 `callbacks`，接在原本的後面，在行程內收各節點耗時與模型呼叫的 token，寫回答時一起寫成耗時摘要。不事後向追蹤服務查：span 是批次送出的，一輪結束那一刻多半還沒到。節點是 run 名稱等於 `langgraph_node` 的那些；模型呼叫沿 `parent_run_id` 往上歸給最近的節點，子圖內的節點寫成 `外層/內層`。收集出錯時摘要留空，回答照寫。token 取模型回應的 `usage_metadata`，沒有再看 `llm_output["token_usage"]`；模型串流時不回用量的，token 就是 0
- 每個節點的工具呼叫（`timing.nodes[].tool_calls`，`STEP_FINISHED.metadata.toolCalls` 同一份）有三個來源，名字與對象（標籤檔 `[tools]` 的 `target` 指的參數值）都記：
  - create_agent 的 tools 節點：照節點收到的工具呼叫記，不必做什麼
  - 自寫節點裡呼叫的 LangChain tool：收集器在工具開始時沿 run 的父子關係歸給最近的節點，不必做什麼。要把 `config` 傳給工具（`await tool.ainvoke(args, config)`，或節點簽名收 `config` 再往下傳），平行節點與子圖內節點才歸得對
  - 不經 LangChain tool 的呼叫（例：自己的 client 打外部服務）：在節點裡回報，記到這個節點

    ```python
    from dev.chat.turn_timing import areport_tool_call, report_tool_call

    async def read_item(state, config):
        doc = await my_client.get(ref)                      # 自己的 client，收集器看不到
        await areport_tool_call("get_item", {"ref": ref})  # 參數照工具宣告的對象參數名給
        ...
    ```

    要記對象、在領域層顯示中文名稱，在標籤檔宣告這個工具並寫 `reported_by` 指出回報它的節點（見 `manifest/README.md`）：

    ```toml
    [tools.get_item]
    label = "讀品項"
    target = "ref"
    reported_by = ["flow:read_item"]
    ```

    沒宣告的照舊只記名字，不丟例外

    sync 節點用 `report_tool_call`。在圖外呼叫不做事、不丟例外。經 LangChain tool 的呼叫不要再回報，否則記兩筆。底下是 custom event `kit_tool_called`（`TOOL_CALLED_EVENT`），要在別的執行緒或沒帶 contextvar 的地方回報，把節點的 `config` 用 `config=` 傳進去

`build_record_router` 的三條路徑都只碰呼叫者自己的資料：

| 路徑 | 做什麼 |
|---|---|
| `POST /agent/{id}/feedback` | `{answerId, kind: "thumbs_down"\|"regenerate", note?}`，回 `{signalId}`。不是自己的回答一律 404 |
| `GET /agent/{id}/conversations` | 自己在這個 agent 的對話列表，給「過去的對話」 |
| `GET /agent/{id}/answers?threadId=` | 自己某段對話的回答與 `answerId`，給接回對話時替舊回答掛回饋按鈕。訊息原文照舊從 `/history` 讀 |

待確認佇列、轉評估案例是管理端的事，誰能做由項目決定，本套件不開路徑。項目直接用 `RecordStore`，看別人的對話前呼叫 `record_access` 留紀錄。

### agent 交的那一部分：`submit_record_part`

紀錄由核心寫一筆，但有些欄位只有 agent 跑過才知道。節點呼叫 `dev.chat.record_part.submit_record_part` 交出來，核心在整輪結束時合併、寫一次；agent 不碰資料庫。`recording`（三個入口）與 `record_turns` 都收。

```python
from dev.chat.record_part import submit_record_part

async def mask(state):                      # 第一個節點：遮蔽個資
    if blocked(state):
        submit_record_part(record=False)    # 入口擋下的這一輪不留紀錄
    submit_record_part(question=redact(state["messages"][-1].content))

async def decide(state):                    # 中間：跑到這裡才知道的角色
    submit_record_part(role=decided_role(state))

async def answer(state):                    # 最後：引用了哪幾筆
    submit_record_part(tool_calls=[{"name": "cite", "status": "done", "cited": ids}])

async def clarify(state):                   # 以 interrupt 結束的一輪：回答是卡片上那句話
    submit_record_part(answer=card_text)
    submit_record_part(clarify={"asked": card_text, "candidates": names})
    interrupt({"type": "ask", "text": card_text})

async def search(state):                    # 依據：這一輪回答根據了哪些資料
    rows = await find(state)
    submit_record_part(evidence=[{"source": f"row:{r.id}", "label": r.title} for r in rows])
```

| 參數 | 不交時用 |
|---|---|
| `question` | 請求原文（續答是決定的 JSON） |
| `answer` | 核心從 text 事件收的文字（以 interrupt 結束的一輪通常是空字串） |
| `tool_calls` | 核心從工具事件收的 `{name, status}` |
| `role` | 已驗身分的角色（`role_of`） |
| `record=False` | 照常寫 |
| `evidence` | 不寫（`null`） |
| `clarify` | 不寫（`null`） |
| `detail` | 不寫（`null`） |

- 可以分幾次、在不同節點交；同一欄位以最後一次為準，沒交的不動。合併時 agent 交的蓋過核心的，`tool_calls` 交了就整份取代
- `evidence` 例外：每次交的接在前面交的後面，照交出順序。兩個節點各查一部分依據時兩部分都在
- 核心在整輪跑完才讀（終結事件、例外、取消），最後一個節點交的也算得到。中途失敗或取消照常寫一筆失敗紀錄，帶上已經交的部分
- 以 interrupt 結束的一輪，回答欄只有 agent 知道（例：卡片上那句話）：在 `interrupt()` 前交 `answer`，進中斷那一筆。暫存一輪一個，續答那一輪交的只進續答那一筆
- 交了 `record=False` 的那一輪一筆都不寫（失敗紀錄也不寫），也不記 error log
- 交了 `question` 時原文不寫進紀錄的任何欄位，紀錄這邊的 log 本來就不帶問題
- 值不合法（`question`、`answer` 不是字串，`tool_calls` 轉不成 JSON、`role` 空字串，`evidence` 某項缺 `source` 或 `label`、`version` 或 `readAt` 格式不對，`clarify` 缺 `asked`，`detail` 不是 dict 或轉不成 JSON）當場丟 `TypeError`／`ValueError`，`evidence` 的錯誤訊息指出第幾項；沒接紀錄時交了不會出錯，直接丟掉
- 都不交時紀錄與以前相同

#### 自訂明細：`detail`

共用欄位放不下的結構化結果，用 `detail` 交，跟同一筆回答一起存、一起讀回（`Answer.detail`、管理端單筆的 `detail`）：

```python
submit_record_part(detail={"schema": "demo-result/1", "items": [{"id": "fake-1", "passed": True}]})
```

- 一個 JSON object。格式由 agent 自訂，kit 不驗有哪些鍵、不解讀內容；建議寫在 agent 自己的宣告或契約裡，並放一個格式版本，之後改格式時讀的一方才分得出舊紀錄
- 交了不只一次時整份以最後一次為準，不逐鍵合併
- 不是 dict、轉不成 JSON、含 NaN、Infinity 或 NUL 字元，當場丟 `TypeError`／`ValueError`：這些 Postgres 的 jsonb 不收，等到寫入才失敗會丟掉整筆紀錄
- 寫入後不能改。不要放使用者附檔的內容，放檔案編號

#### 依據與追問：一輪結果的共同形狀

各 agent 的依據原本各記各的（有的塞在工具呼叫裡某個特定名字的項目，有的只在圖的狀態裡），讀紀錄的一方只能為某一個 agent 寫死。`evidence`、`clarify` 是所有 agent 共用的形狀，管理端單筆原樣帶出。

| 欄位 | 形狀 |
|---|---|
| `evidence` | 清單，每項 `{source, label, url?, excerpt?, version?, readAt?, check?}`。`source` 由 agent 自訂、可穩定比對（例 `row:123`、`repo:owner/name#path@sha`），`label` 給人看，`url`、`excerpt` 可選；`version`、`readAt` 見下面「依據的版本」；`check` 由引用查核寫，見「引用查核」。不收其他鍵 |
| `clarify` | 這一輪在追問時給 `{asked, candidates}`：問了什麼、候選清單（可空，不給存成 `[]`）。沒有追問就不交，存 `null` |

- 什麼算依據：回答實際根據的那幾筆資料，人看了能回頭查證的單位（一列資料、一份文件的一段、一個檔案的某一版）。查過但沒用上的不算；模型自己的推論不算
- 為什麼不放在 `tool_calls`：`tool_calls` 記的是這一輪做了哪些呼叫，一次呼叫可以帶回多筆依據，也可以一筆都沒用上；依據也不一定來自工具（例：前一個節點撈好的資料）。兩者分開，讀紀錄的一方不必知道某個 agent 把依據塞在哪個工具名稱底下
- 遮蔽由 agent 在交出前做：核心不看內容，`label`、`excerpt` 照交的原樣寫進紀錄、由管理端單筆送出。不該留下的字（個資、密鑰）要在節點裡先拿掉
- `excerpt` 只放摘錄（人判斷這筆依據用得對不對所需的那一兩句），不放整份文件：核心不截斷，交多少存多少、單筆就回多少。含 NUL 字元（`\x00`）的字串 Postgres 存不進去，交出時就丟 `ValueError`
- 結果種類（完成、中斷、失敗）照舊看 `outcome`，不在這兩欄

#### 依據的版本：事後看得出依據改過沒

只記「哪份、叫什麼、摘錄」時，事後核對回答看不出當時讀的是哪一版。每項依據可以多帶兩個選填欄位：

| 欄位 | 形狀 |
|---|---|
| `version` | `{kind, value}`。`kind` 三選一：`commit`（`value` 是 git 的 40 字 hex sha）、`updated_at`（來源自己記的更新時間，ISO 8601 帶時區）、`content_hash`（讀到的內容雜湊，`sha256:` 加 64 字 hex） |
| `readAt` | 讀到的時間，ISO 8601 帶時區 |

格式不對（`kind` 不是這三種、commit 不是 40 字 hex、時間沒時區、雜湊不是 `sha256:<64 字 hex>`）當場丟錯。照交的原樣存，舊紀錄沒有這兩欄照常讀。

依來源選一種：

```python
# 有 git 的來源（repo 裡的 ADR）：記 commit，url 指向那個 commit 的那份檔案。kit 不組 url
submit_record_part(evidence=[{
    "source": "repo:owner/name#docs/adr/0007.md",
    "label": "ADR 0007",
    "url": f"https://github.com/owner/name/blob/{sha}/docs/adr/0007.md",
    "version": {"kind": "commit", "value": sha},
    "readAt": now.isoformat(),
}])

# 自己有更新時間的來源（GitHub Project 的工作項目）：記它的 updatedAt
submit_record_part(evidence=[{
    "source": f"project-item:{item.id}",
    "label": item.title,
    "version": {"kind": "updated_at", "value": item.updated_at},  # 例 "2026-01-01T00:00:00Z"
    "readAt": now.isoformat(),
}])

# 沒有版本也沒有可靠更新時間、重新匯入會整份覆蓋的來源（知識庫條目）：記讀到的內容雜湊
digest = hashlib.sha256(entry.text.encode()).hexdigest()
submit_record_part(evidence=[{
    "source": f"kb:{entry.id}",
    "label": entry.title,
    "version": {"kind": "content_hash", "value": f"sha256:{digest}"},
    "readAt": now.isoformat(),
}])
```

有可靠更新時間的來源也可以兩者都記：`version` 用 `updated_at`，`readAt` 記讀的時間。

管理端單筆要標「此後已改過」時，項目注入 `evidence_changed`（見「管理端讀紀錄」），拿 `version` 跟來源現在的那一版比。

為什麼用 contextvars（同 `emit_flywheel_signal`）而不用其他形狀：graph 的 state 欄位要每個項目的 state 都加同名欄位，自己實作 `ChatAgent` 的也沒有 state 可讀；`CUSTOM` 事件會原樣送到前端，遮蔽前後的問題與引用明細都不該出去；給 `RecordingConfig` 一個回呼只拿得到請求與身分，拿不到節點跑出來的東西，而且 MCP 入口沒有 `RecordingConfig`。三個入口都經 `run_turn`，暫存在那裡開，走的是同一條路。

### 引用查核：`CitationGate`

回答附的每一條依據，都要在這次執行實際取到的來源裡找得到。查核是一個節點，掛在交出回答之前：

```python
from dev.chat.citation import Citation, CitationAction, CitationGate, CitedAnswer, Source


class CheckCitations(CitationGate):
    async def cited(self, state):
        return CitedAnswer(
            citations=[Citation(source=c["source"], label=c["title"], excerpt=c["quote"]) for c in state["citations"]],
            sources=[Source(id=s["id"], text=s["text"]) for s in state["sources"]],
        )

    async def deliver(self, state, report):      # 交出：沒有問題，或處置是 MARK
        note = f"（{len(report.missing)} 條依據查不到）" if report.missing else ""
        return {"messages": [AIMessage(content=state["draft"] + note)]}

    async def withhold(self, state, report):     # 不交出：處置是 BLOCK 或 REWRITE
        return {"messages": [AIMessage(content="找不到可靠的依據，這題先不回答。")]}

    @text_reply_node                             # 這個節點自己把文字送給使用者時才要
    async def __call__(self, state):
        return await super().__call__(state)


builder.add_node("check_citations", CheckCitations(on_missing=CitationAction.BLOCK))
```

| 參數 | 內容 |
|---|---|
| `on_missing` | 必填，kit 沒有預設。`BLOCK` 擋下、`MARK` 標記後照交、`REWRITE` 交回重寫；也可以給函式 `(state, results) -> CitationAction` |
| `on_uncited` | 回答一條依據都沒附時的處置。預設照常交出（寒暄沒有依據可附）。每個回答都該有依據的 agent 要設，不然模型不附依據就繞過查核。設 `MARK` 時 `report.missing` 是空的，`deliver` 要看 `report.action` |
| `checker` | 預設 `ExactCitationChecker`。語意比對自己實作 `CitationChecker`：每條依據回一筆 `CitationResult`，少回或順序不對就丟錯 |

預設的比對：先用 `source` 找來源，再看 `excerpt` 有沒有逐字出現在那份來源裡。空白與全半形的差異不計，數字不能被切斷（`5件` 不算出現在 `15件` 裡；`15，20 日` 的逗號是句讀，引 `15` 找得到）。編號對而內容被改過、沒附 `excerpt`，都是找不到。很短的摘錄容易剛好出現在來源裡，提示詞要求模型附完整的一句。

接的時候要注意：

- **`sources` 只放這次執行取到的**，不是整個資料庫，也不是上一輪留在 state 裡的（state 欄位掛在外層圖、有 checkpointer 時會跨輪保留，每輪開頭要清）。範圍放大的話，模型引了沒讀過的東西也會過，kit 看不出來
- **回答的草稿放自己的 state 欄位，不要先放進 `messages`**。放進去的話，擋下之後草稿仍在對話歷史裡。產生草稿的模型節點也不要貼 `@llm_reply_node`，token 會在查核之前就串給使用者
- 接在開放出口（`build_react_open_exit` 的 `after`）時回答已經在 `messages` 裡：用同一個 `id` 的 `AIMessage` 取代它，`__call__` 不要貼 `@text_reply_node`
- `REWRITE` 之後怎麼走由項目的條件邊決定，`withhold` 回一個 state 欄位讓它判斷。次數上限也由項目管，例如 `on_missing` 給函式，重寫過一次就改回 `BLOCK`
- 查核器丟例外時這一輪失敗，回答不會交出

結果寫進紀錄 `evidence` 每一項的 `check`，管理端單筆讀得到：

| 鍵 | 內容 |
|---|---|
| `found` | 找得到是 `true` |
| `reason` | 找不到的原因。找得到時沒有這個鍵 |
| `action` | 找不到時採用的處置：`block` 或 `mark` |

- 掛了查核就由它交 `evidence`，其他節點不要再交同一批，會重複
- 交回重寫的那一版不進紀錄，只記一行 log（條數）：`evidence` 是累加的，進了會跟最後交出那一版的依據混在一起
- 一條依據都沒附的，`evidence` 是空清單，採用哪種處置不另外記

### 人的決定：續答那一輪

接了 `recording`（核心）時，中斷那一輪的回答記下停在哪幾張卡片（`interrupt_ids`，與送給客戶端的 `interruptId` 同一個值），續答那一輪記人的決定（`decision`）：

| 欄位 | 從哪裡來 |
|---|---|
| `user_id`、`role` | 這一筆回答的行為者：已驗身分的使用者，角色是合併後的（agent 交了就用 agent 的） |
| `decided_at` | 續答請求進來的時間（UTC） |
| `interrupt_id` | 客戶端 `resume[].interruptId`，比對過才會跑圖 |
| `action` | `confirm` 或 `cancel`，照 `dev.chat.confirm_gate.read_decision`：`payload` 是 dict 且 `confirmed` 為真值才算確認；`status: "cancelled"` 與認不得的形狀一律 `cancel` |
| `edited`、`reason` | `payload` 的 `edited`、`reason` 鍵，有才帶；`reason` 不是字串時存成 JSON 字串 |

中斷那筆與續答那筆查得出是同一件事：同一個對話鍵，續答的 `decision.interrupt_id` 在中斷那筆的 `interrupt_ids` 裡。`interruptId` 對不上被拒的續答沒有跑圖，照舊不寫。`record_turns`（舊接法）不記這兩欄：它拿不到客戶端回應的 `interruptId`。

### 管理端讀紀錄：`build_record_admin_router`

依 agent 列出回答、看單筆，跟使用者自己的 `build_record_router` 分開掛（通常掛在另一個 prefix）：

```python
from dev.chat.record_admin import RecordScope, build_record_admin_router


def scope_of(identity, agent_id):
    # 項目自己的權限規則：看不到回 None；平台管理者回 all_tenants()；其餘回自己租戶
    ...


app.include_router(
    build_record_admin_router(
        store=lambda r: r.app.state.record_store,
        verify_token=verify,
        agent_ids=["assistant"],
        scope_of=scope_of,                       # 可以是 async
        trace_links=lambda tid: {"traces": f"{TRACE_UI}/{tid}"},  # 選填
        trace_retention_days=30,                 # 選填
        evidence_changed=evidence_changed,       # 選填：依據之後改過沒
    ),
    prefix="/admin",
)
```

| 路徑 | 做什麼 |
|---|---|
| `GET /agent/{id}/records` | 查詢參數 `entry`、`excludeEntry`、`outcome`（都可重複）、`since`、`until`（ISO 8601，要帶時區，沒帶回 422）、`cursor`、`limit`（1–200）。回 `{records: [{answerId, createdAt, tenantId, userId, role, entry, question, outcome, totalMs, traceId}], nextCursor}`，新的在前 |
| `GET /agent/{id}/records/{answerId}` | 完整的一筆：上面那些加 `threadId`、`turnKind`、`answer`、`toolCalls`、`version`、`timing`、`traceLinks`、`interruptIds`、`decision`（`{userId, role, decidedAt, interruptId, action, edited?, reason?}`，續答才有）、`evidence`（每項多 `changedSince`）、`clarify`、`detail`（agent 自訂，原樣）（後三欄 agent 沒交或舊列是 `null`，列表不帶）。每讀一次寫一筆查看紀錄 |

- `scope_of(identity, agent_id)` 回 `RecordScope`：`None` 或 `RecordScope.none()` 看不到，兩條路徑都 403；`RecordScope.all_tenants()` 看全部租戶；`RecordScope.of("t1", ...)` 只看這些租戶。列出與單筆套同一個範圍，範圍外與不屬於這個 agent 的單筆一律 404，不透露存不存在。預設失敗是收窄：要看全部得明確回 `all_tenants()`
- 查看紀錄寫不進去就回 500、不給內容
- `traceLinks` 是 `{名稱: {url, expired}}`。給了 `trace_retention_days`，回答超過保留天數時 `expired: true`、`url: null`。沒注入 `trace_links` 或回答沒有 trace id 時是 `null`
- 角色預設讀已驗身分的 `role`（`role_of=` 換），寫進查看紀錄；取不到回 403
- `evidence` 每項的 `changedSince`：`true` 此後已改過、`false` 沒改、`null` 不知道。單筆讀取時對每項有 `version` 的依據呼叫一次 `evidence_changed(agent_id, item)`（可以是 async，回 `bool` 或 `None`）。沒注入、那項沒有 `version`、回 `None` 或不是 bool、丟錯、逾時都是 `null`；丟錯與逾時記 warning，整筆照回 200
- 一筆的幾項並行問，總共最多等 `evidence_changed_timeout` 秒（預設 2）：沒有上限時一項慢就拖住整筆詳情，畫面一直轉圈、沒有錯誤訊息。超過的那幾項是 `null`。同步的 `evidence_changed` 放到執行緒跑，逾時就不等它。列表不呼叫

```python
async def evidence_changed(agent_id, item):
    version = item["version"]
    source = item["source"]
    if version["kind"] == "commit":
        # 那份檔案在 commit 之後、預設分支上有沒有新的 commit 碰過它
        repo, path = parse_repo_source(source)
        return await git_host.path_changed_since(repo, path, version["value"])
    if version["kind"] == "updated_at":
        current = await project_items.updated_at(source)
        return None if current is None else current > datetime.fromisoformat(version["value"])
    if version["kind"] == "content_hash":
        text = await knowledge_base.text_of(source)
        return None if text is None else f"sha256:{hashlib.sha256(text.encode()).hexdigest()}" != version["value"]
    return None
```

`evidence_changed` 要自己控制每次呼叫的花費（快取、批次）：一筆幾項就呼叫幾次，每讀一次單筆都會再問。

### 系統訊號：`@flywheel_signal`

節點判斷「這一輪可疑」時送系統訊號，跟倒讚一起進待確認佇列。子類由項目宣告在節點上：

```python
from dev.chat.declare import emit_flywheel_signal, flywheel_signal


@flywheel_signal("empty_result")
async def search(state):
    rows = await run_query(state)
    if not rows:
        emit_flywheel_signal("empty_result", note="查無資料")
    ...
```

`assert_flywheel_signals(graph)` 讀帶宣告的節點原始碼（AST），宣告了卻沒有對應的 `emit_flywheel_signal("<子類>")`、送了未宣告的子類、子類不是字串字面值，都會紅。放在組裝根或測試裡。選 AST 而不是執行時檢查，是因為系統訊號本來就有條件才送，執行時分不出「這次條件沒成立」與「根本沒接上」。所以送出呼叫要寫在節點本體、子類寫字面值。

送出的訊號先放在這一輪的暫存裡，`record_turns` 寫完回答後才連到那筆回答寫入。沒接 `record_turns` 時送出不會出錯，訊號直接丟掉。

## 節點 span 的判斷欄位：`NodeObserver`

給監控介面判斷「慢在等還是慢在做」、錯在哪個節點、慢的是哪一筆。kit 不依賴 OpenTelemetry，自己不開 span：`dev.chat.span_fields.NodeObserver` 是一個 LangChain callback handler，依 run 算出欄位，在每個 run 結束時呼叫項目注入的 `sink(run_id, attributes)`，由項目寫上自己追蹤的那個 span。

```python
from dev.chat.span_fields import NodeObserver

observer = NodeObserver(
    sink,                          # 項目注入：(run_id, attributes) → 寫上那個 run 的 span
    correlation_id="ticket-0001",  # 選填：項目的關聯編號，識別字形狀（英數與 _.:/@+-，最長 128）。不要用電話、email 這類個資
    enqueued_at=job.enqueued_at,   # 選填：任務排入佇列的時間，epoch 秒（time.time() 同一個時鐘）
)
async for event in router.astream_events(thread_id=..., message=..., callbacks=[observer]):
    ...
```

一輪用一個。**排在追蹤的 handler 前面**：sink 在 run 的結束 callback 裡呼叫，追蹤先把 span 關了就寫不上，也不會報錯。OpenTelemetry 的 LangChain instrumentation 把自己的 handler 接在每個 callback manager 的最後，所以放進 `callbacks` 就對；Langfuse 這類放在 `callbacks` 裡的，`NodeObserver` 要排在它前面。

### 屬性

| 鍵 | 在哪種 span | 意義 |
|---|---|---|
| `kit.correlation_id` | 全部 | 項目宣告的關聯編號；沒給就不記 |
| `kit.queue.duration_ms` | 根、入口節點 | 排入時間到開始執行。入口節點是最外層第一步的節點，只記第一次嘗試（重試前的等待是前幾次的執行與退避）；後面的節點是在等前一個節點，不記。`__start__` 這類 LangGraph 內部節點不算。沒給排入時間就不記，不拿開始時間代替 |
| `kit.node.outcome` | 根、節點 | `success`、`error`、`interrupted`、`cancelled`。有節點停下等人時根也是 `interrupted`；串流的消費端提早結束（`GeneratorExit`）算 `cancelled` |
| `error.type` | 根、節點 | 失敗時的例外類別名，不帶訊息 |
| `kit.node.retries` | 節點 | 這次執行前，同一個 task 已失敗幾次（LangGraph `RetryPolicy` 每次重試是一個新的 run；`Send` 分出的 task 各算各的） |
| `gen_ai.request.model` | 模型呼叫 | 模型名（LangChain 的 `ls_model_name`） |
| `gen_ai.usage.input_tokens`、`gen_ai.usage.output_tokens` | 模型呼叫 | 模型回的用量；沒回就不記 |
| `gen_ai.response.finish_reasons` | 模型呼叫 | 結束原因（string[]） |
| `kit.llm.streaming` | 模型呼叫 | 這次有沒有串流 |
| `kit.llm.time_to_first_token_ms` | 模型呼叫 | 串流時開始到第一個有內容的片段（空片段不算，推理模型的思考片段是空字串，所以量到第一個可見文字）；非串流不記 |
| `kit.retrieval.requested` | 檢索 | 要求幾筆。callback 拿不到 retriever 的 `k`，由呼叫端宣告：`retriever.with_config(metadata={"kit.retrieval.requested": 5})` |
| `kit.retrieval.returned` | 檢索 | 回傳幾筆 |

- 名稱照 OpenTelemetry GenAI 語意慣例，慣例沒有的用 `kit.` 前綴。耗時不另記，span 自己的長度就是
- 「根」是 graph 的 root chain run。OpenTelemetry instrumentation 底下它是 `LangGraph.workflow` 那個 span；外面那層 `invoke_agent` 是 instrumentation 自己包的，沒有 run id，kit 寫不到
- 模型端的重試（SDK 的 `max_retries`）在 callback 看不到，不在 `kit.node.retries` 裡

### 內容不進 span

sink 收到的屬性過白名單（`SPAN_ATTRIBUTES`）：鍵只能是上表的，值只能是數字、布林或識別字形狀的短字串，不合的鍵整個丟掉並記 error log。使用者原文、prompt、模型輸出、錯誤訊息原文都不會經 kit 交出去。

kit 擋不到追蹤自己記的內容，這是項目的責任：

- `opentelemetry-instrumentation-langchain` 預設把 prompt 與模型輸出寫上 span。關掉要設 `TRACELOOP_TRACE_CONTENT=false`（該套件 README 的 Privacy 段）
- 同一個套件在 run 失敗時把 `str(error)` 寫進 span status、並 `record_exception`（含訊息與堆疊），沒有設定可關。例外訊息帶使用者原文的節點，原文會進監控；要擋得在項目的 span processor 或 collector 過濾

### 項目的 sink 範例（OpenTelemetry LangChain instrumentation）

instrumentation 依 LangChain run id 記它開的 span。它的 handler 在每個 callback manager 建立時被加進去，可以從一個空的 manager 拿到。`spans` 是該套件的內部欄位，升版要重驗：

```python
from langchain_core.callbacks import CallbackManager

LangchainInstrumentor().instrument()
handler = next(h for h in CallbackManager(handlers=[]).handlers
               if type(h).__name__ == "TraceloopCallbackHandler")

def sink(run_id, attributes):
    holder = handler.spans.get(run_id)
    if holder is not None:
        holder.span.set_attributes(dict(attributes))
```

OpenObserve 把屬性名的 `.` 換成 `_`（`kit.node.outcome` → `kit_node_outcome`）。`dev-trace` 摘要讀得到這些欄位時多印排隊、執行與結果，見 `trace/README.md`。

## 圖的描述介面

`dev.chat.declare` 有兩個結構性介面：`GraphIntrospectable`（中立的節點、邊、flow 名，與 `dev.contracts.graph` 同一個物件）與 `FlowGraphs`（各 flow 與整張的已編譯 LangGraph 圖）。v0.5.0 起只實作後者那三個成員的類別不再算 `GraphIntrospectable`，見根目錄 README 的「相容性變更」。`IntentRouter` 兩個都滿足。

## 相依

`uv tree` 裡會看到 `opentelemetry-api`：它是 FastAPI 0.143 起的硬相依，只有 API、沒有 SDK。本套件不 import 它，也不帶 `opentelemetry-sdk` 或 `langfuse`（`tests/test_dependency_tree.py` 守）。
