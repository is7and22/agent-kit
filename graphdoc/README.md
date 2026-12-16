# dev-graphdoc

agent 說明文件產生器。只讀宣告與圖，產出一份給人讀的 markdown 與一份給機器讀的 facts JSON；`--check` 重產後與版控中的兩份逐位元比對，文件與程式分岔就紅。

沒宣告的地方寫「未宣告」，不從程式碼推導。kit 不認得任何項目：項目特有的段落與不變量檢查由項目註冊進來。

## 注入什麼

| 東西 | 由誰給 |
|---|---|
| 建圖的 hook（含假 LLM、checkpointer 等替身） | 項目的 `GraphDocProject.build_agent` |
| tool 目錄 | `GraphDocProject.tools` |
| LLM 角色（`LlmRoles` 或形狀相同的物件） | `GraphDocProject.llm_roles` |
| 護欄政策登記表 | `GraphDocProject.guardrail_policies` |
| 項目的不變量檢查、擴充段落 | `GraphDocProject.invariant_checks`、`sections` |

產生器本身不取任何外部資源，也不 import `dev.infra`。

## 最小用法

```python
# my_agent/docs.py
from pathlib import Path

from dev.graphdoc import GraphDocProject

PROJECT = GraphDocProject(
    slug="sample_agent",
    config_path=Path(__file__).parent / "graphdoc.toml",
    build_agent=lambda: build_agent(llm=FakeLlm(), checkpointer=InMemorySaver()),
    tools=lambda: ALL_TOOLS,
)
```

```toml
# my_agent/graphdoc.toml（路徑相對於本檔）
title = "範例助手"
invariants = "invariants.toml"
prompts = [{ module = "my_agent.prompts", name = "SYSTEM_PROMPT" }]   # 模組裡的字串常數
prompt_files = [{ path = "prompts/aide.system.prompt" }]             # dev-prompts 的提示詞檔
prompt_lock = "../prompts.lock.json"                                  # 選填，文件多印評估狀態
node_labels = "node_labels.toml"                                      # 選填，流程圖的節點名稱
non_node_checkpoints = [{ checkpoint = "evaluation", where = "部署前跑 eval 案例" }]
not_applicable_checkpoints = [
    { checkpoint = "planning", reason = "下一步由路由函式決定，不讓 LLM 規劃" },
]
```

```sh
graphdoc --project my_agent.docs:PROJECT --out docs/graph            # 產生
graphdoc --project my_agent.docs:PROJECT --out docs/graph --check --require-declared   # CI
```

## 產出的段落

人工宣告來源、System Prompt 指紋（不印原文；登記了 `prompt_lock` 時，提示詞檔多印評估狀態，`未評估` 與鎖檔對不上照實寫出）、節點 × 檢查點矩陣（含無法判定的原因、非節點層級的檢查點、沒有宣告的檢查點）、不變量（已知違反、報告、需求覆蓋率）、Slot、Tool 語意與契約、錯誤處理（tool 的錯誤宣告與 graph 外層）、LLM 角色、護欄政策、元件圖、Intent 設定與 Flow 清單、擴充段落、流程圖、原始 LangGraph 圖。

## 流程圖

給人讀的那張圖。節點顯示標籤檔宣告的名稱，條件邊畫成菱形：一組條件邊一個菱形，菱形裡是標籤檔宣告的判斷（沒宣告寫路由函式名），分支線上是 `@route_labels` 的說明（沒宣告就寫路由鍵，鍵等於目標名時省略）。開始與結束畫成圓角，不帶 LangGraph 的預設樣式。版面交給 Mermaid 自動排。原始 LangGraph 圖照舊留在附錄，除錯用。

```toml
# my_agent/node_labels.toml：每個圖節點一節，id 用圖上的寫法（flow 內是 flow:node）
[nodes."request:collect"]
label = "收集欄位"   # 必填
domain = "N1"        # 選填：設計節點代號，圖上前置，也原樣進 facts JSON 的 flowchart.labels
group = "甲區"       # 選填：節點屬於哪一區，進 facts JSON；一個節點寫了，每個圖節點都要寫

[routes.route_after_collect]   # 路由函式名（add_conditional_edges 的分支名）
label = "欄位齊了嗎"           # 必填：菱形裡寫要判斷什麼
```

- 解析由 `dev.manifest.labels` 負責，正式環境產生 manifest 讀的是同一份檔。manifest 多認的欄位（`[groups.<id>]`、`parallel_group`、`emits`）graphdoc 不輸出，facts 與流程圖不受影響，見 `manifest/README.md`
- 宣告了圖上沒有的節點 id 或路由函式：產生器直接報錯並列出是哪些
- 圖上有而沒宣告的節點顯示 id、路由函式顯示函式名，列在圖下的「未宣告」；設定了 `node_labels` 時 `--require-declared` 會擋
- 框架的節點與路由不必宣告：LangChain middleware 的節點（`<名字>.<hook>`）不算未宣告，kit 外層的上下文管理節點（`ThreadTurnLimit.before_agent`、`SummarizationMiddleware.before_agent`）同形狀也一樣；create_agent 的路由函式（`model_to_tools` 這些）沒宣告時用 `dev.manifest.ROUTE_LABELS` 的判斷文字
- 工具的領域名稱寫在 `[tools.<工具名>]`（`label` 必填、`target` 選填）。圖上有工具節點時，工具沒寫算未宣告，facts 的 `flowchart` 多出 `tool_labels` 與 `undeclared_tool_labels`，設定了 `node_labels` 時 `--require-declared` 會擋
- 自寫節點回報的工具（`report_tool_call`）從圖上讀不到：寫了 `[tools.<工具名>]` 要加 `reported_by = ["<圖節點 id>"]`，否則算宣告了圖上沒有的工具而報錯；`reported_by` 的節點 id 不在圖上也報錯。沒宣告的回報 `--require-declared` 不擋：產生文件時看不到執行期回報了哪些名字，紀錄照舊只記名字
- 沒有 `node_labels` 的設定檔照舊可用：流程圖顯示 id，其他段落不變，`--require-declared` 不因標籤擋

### 區（`group`）

節點多的流程一張圖看不清楚，項目的文件頁可以先畫幾個區、再畫每區的節點。區的歸屬記在標籤檔的 `group`，graphdoc 只輸出，不畫分區圖；`[routes.*]` 沒有 `group`，判斷屬於哪一區由畫面依來源節點推。

標籤檔有任何一個節點寫了 `group`，facts JSON 的 `flowchart` 多三樣：

| 鍵 | 內容 |
|---|---|
| `labels.<節點 id>.group` | 區名；這個節點沒寫是 `null` |
| `groups` | 區清單 `[{"name": 區名, "nodes": [節點 id, ...]}]`。區依在標籤檔第一次出現的順序，區內節點依標籤檔順序 |
| `ungrouped` | 圖上沒有區的節點 id（含標籤檔整節沒寫的），依圖上順序 |

markdown 的流程圖段下多一張「節點與區」表。

- 一致性：同一個標籤檔只要有一個節點寫了 `group`，每個圖節點都要寫。帶 `--check` 或 `--require-declared` 時，`ungrouped` 裡每個節點各報一行錯，結束碼 1
- 一個都沒寫的標籤檔不出上面三樣，facts 與 markdown 跟加這一欄之前逐字相同，也不檢查

## 「未宣告」與「無法判定」

| 狀態 | 意思 | `--require-declared` |
|---|---|---|
| 未宣告 | 沒寫宣告：項目自有節點缺 `@node_io`／`mark_node`、tool 缺 `@domain_tool(effect=)`、檢查點沒有任何落點 | 擋 |
| 無法判定 | 宣告了，靜態看不出有沒有兌現（例：`interrupt()`、只宣告護欄而沒有 `enforces` 指到政策） | 不擋 |

kit 自己的框架節點（`IntentRouter` 的入口節點、ReAct 迴圈的 `model` 節點與所有 LangChain middleware 節點，項目自己寫的 middleware 也算）不算在項目頭上；ReAct 子圖的 `ToolNode` 綁的是項目的 tool，歸項目，它本身就算工具呼叫的宣告。巢狀子圖（`add_node("x", compiled)`）在已編譯圖上 `mark_node` 就算宣告。

## 不變量

不變量檔（TOML）每條標 `check = "auto"` 或 `"manual"`。auto 要在 `invariant_checks` 登記檢查；kit 只內建 `conditional-edge-naming`（項目自有節點的條件邊不得用目標節點名當條件）。VIOLATED 本身不擋 CI，同一條上次 PASS、這次 VIOLATED 時 `--check` 紅。回歸讀上一份 facts JSON，不解析 markdown。

## 擴充段落

```python
ExtraSection(key="downstream", title="下游追蹤",
             collect=lambda agent: {...},          # 進 facts JSON 的 extensions.downstream
             render=lambda data: ["...markdown 行..."])
```

擴充的資料與輸出都在 `--check` 比對範圍內。
