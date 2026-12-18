# dev-graphdoc

agent 說明文件產生器。只讀宣告與圖，產出一份給人讀的 markdown 與一份給機器讀的 facts JSON；`--check` 重產後與版控中的兩份逐位元比對，文件與程式分岔就紅。

沒宣告的地方寫「未宣告」。文件開頭由粗到細的四段另外會從圖與執行期物件推，推的與宣告對不上時列出來。kit 不認得任何項目：項目特有的段落與不變量檢查由項目註冊進來。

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

最前面四段由粗到細，見下一節：一句話、脈絡、階段、各階段的節點。後面依序是：

人工宣告來源、System Prompt 指紋（不印原文；登記了 `prompt_lock` 時，提示詞檔多印評估狀態，`未評估` 與鎖檔對不上照實寫出）、節點 × 檢查點矩陣（含無法判定的原因、非節點層級的檢查點、沒有宣告的檢查點）、不變量（已知違反、報告、需求覆蓋率）、Slot、Tool 語意與契約、錯誤處理（tool 的錯誤宣告與 graph 外層）、LLM 角色、護欄政策、元件圖、Intent 設定與 Flow 清單、擴充段落、流程圖、原始 LangGraph 圖。

## 由粗到細的四段

| 段落 | 內容 |
|---|---|
| 一句話 | `[context]` 的 `summary`；宣告了 `pattern` 時多一行代理模式 |
| 脈絡 | 一張圖：agent 是一個方塊，輸入、輸出、外部服務在四周，不畫內部節點。下面附說明表 |
| 階段 | 一張圖：只畫階段，不畫節點與外部服務。虛線是迴圈，六角形是分流 |
| 各階段的節點 | 每階段一張表：做什麼、種類、用哪份提示詞 |

下面的宣告都寫在 `graphdoc.toml`，全部選填，一個都不寫也產得出來：

```toml
pattern = "evaluator-optimizer"
failure_nodes = ["fail"]

[context]
summary = "把一批假資料寫成一份假報告。"
inputs = [{ name = "假資料", note = "一批文字" }]
outputs = [{ name = "假報告", note = "一份文字" }]
externals = [{ name = "假資料庫", note = "讀資料", covers = ["read_page"] }]

[stage_notes]          # 階段 id → 一句說明
"評審" = "不過就退回改寫。"

[node_kinds]           # 只補推不出來的：model、rule、tool、mixed
load = "rule"
```

節點、階段的 id 寫錯，或值不在值域內，產生器直接報錯。

### 脈絡

從程式推得出的外部服務有三種：工具（`effect = ui` 的不算）、能力（`@requires_capability`）、節點碰得到的 `EXTERNAL_DATA_FLOWS`。

- 沒宣告 `externals`：直接列推出來的
- 有宣告：`covers` 寫它對應到哪些工具名、能力 id 或 `provider`，省略就拿 `name` 比。推得出而沒宣告的、宣告了而推不出的，分開列在圖下，不擋 `--check`
- 沒宣告輸入輸出而圖的 state 有 `messages`：寫「使用者訊息」與「回答」

### 代理模式

`pattern` 的值域取自 Anthropic〈[Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)〉：`prompt-chaining`、`routing`、`parallelization`、`orchestrator-workers`、`evaluator-optimizer`、`autonomous-agent`。不從圖推，沒宣告就不顯示。

### 階段

依序取第一個有的：

| `stages.source` | 條件 | 階段 |
|---|---|---|
| `group` | 標籤檔寫了 `group` | 一區一個，依標籤檔順序。flow 裡的節點沒寫時跟著 flow；`[groups.<id>]` 有 `label` 就顯示它 |
| `phase` | 每個節點都宣告了 `phase` | 一個 phase 一個，依流程走向 |
| `flow` | agent 由具名 flow 組成（`IntentRouter`） | 進 flow 之前（`_before`）、每個 flow、離開 flow 之後（`_after`） |
| `whole` | 都沒有 | 整張圖一個（`_whole`） |

- 同一對階段同方向只畫一條。走回前面階段的畫成虛線，整個在一個階段裡的迴圈畫成指到自己
- 到失敗節點的邊全部合成一條「失敗」，來源階段列在圖下
- 沒宣告 `failure_nodes` 時依節點名推：名稱含 `fail`、`failed`、`failure`、`error`，而且後面不再接其他節點。圖下會註明是推的
- 不是 `StateGraph` 編出來的圖讀不到邊，只列階段

### 節點種類

| `kind` | 顯示 | 怎麼推 |
|---|---|---|
| `model` | 模型 | 節點碰得到登記的提示詞、`Prompt` 或 LangChain 模型物件，或貼了 `@llm_reply_node` |
| `tool` | 工具 | `ToolNode`，或經 `grant_tools` 拿到工具 |
| `mixed` | 混合 | 上面兩種都有 |
| `rule` | 規則 | 貼了 `@text_reply_node` |
| `none` | 無 | 推不出，也沒在 `node_kinds` 宣告 |

推論只看節點函式的閉包、引用到的全域與屬性，不執行節點。找不到模型不等於沒有用，所以用規則處理的節點大多要自己宣告。宣告與推出來的不一致時以推出來的為準，列在節點表後面。宣告 `mixed` 而只推得出其中一種時採用宣告。

facts JSON 對應的欄位：`context`、`pattern`、`stages`、`kind_conflicts`，以及每個節點的 `kind`、`kind_source`（`inferred`、`declared` 或 `null`）、`prompts`。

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
