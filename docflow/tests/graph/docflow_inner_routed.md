<!-- 由 dev.graphdoc 產生，請勿手動編輯；改宣告後重跑產生器 -->

# docflow 內層圖：設了全部路由設定點：agent 說明文件

## 一句話

未宣告（設定檔的 `[context]` 沒有 `summary`）。

## 脈絡

```mermaid
flowchart LR
    agent["docflow 內層圖：設了全部路由設定點"]
```

輸入、輸出與外部服務都沒有宣告，也推不出來。

## 階段

標籤檔沒有分區，階段依節點宣告的 `phase`。虛線是迴圈，六角形是分流。

```mermaid
flowchart TB
    subgraph flow["流程"]
        s0{{"準備"}}
        s1["產出"]
        s2["審稿"]
        s3["收尾"]
        s0 -->|"每組平行摘要"| s1
        s0 -->|"沒有任何組（含全部被略過）"| s3
        s1 --> s2
        s2 -.->|"合併後關卡全過"| s1
        s2 -.-> s2
        s2 -->|"通過或高風險"| s3
    end
    failed(["失敗"])
    flow -->|"失敗"| failed
```

會走到失敗的階段：準備、審稿、收尾。失敗節點：`fail`（依節點名推的，設定檔沒有 `failure_nodes`）

## 各階段的節點

種類後面標「宣告」的是設定檔寫的，其餘從程式推出來；「無」是推不出也沒宣告。

### 準備

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `load` | Loader 讀進集合，項目全文存進 DocStore；state 只留 id 與 hash | 無 | — |
| `redact` | 逐件遮蔽；回空字串的件略過並記下 id，丟例外（重試用完）就整個集合標 fail，不送原文 | 無 | — |
| `group` | 把遮蔽後的項目分組 | 無 | — |
| `select_examples` | 挑摘要用的範例並遮蔽；評估模式一律排除本集合 | 無 | — |

### 產出

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `summarize` | 一組一次模型呼叫寫摘要；內容與設定沒變就沿用上次 | 模型 | `docflow.summarize` |
| `combine` | 把各組摘要合成一份 | 模型 | `docflow.combine` |
| `extract` | 依欄位定義抽值，引文對不回原文的值清空 | 模型 | `docflow.extract` |

### 審稿

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `gate` | 合併或改寫的產出過關卡；任一阻擋項不過就標 fail，不進抽取與評審 | 無 | — |
| `rule_check` | 逐條跑規則檢查，結果存 DocStore | 無 | — |
| `judge` | 模型照固定步驟逐項評審，結果存 DocStore | 模型 | `docflow.judge` |
| `aggregate` | 彙總這一輪的檢查結果下判定，每輪寫一筆審稿紀錄 | 無 | — |
| `revise` | 只帶不合格項與證據重寫，回到規則檢查 | 模型 | `docflow.revise` |

### 收尾

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `empty` | 沒有任何組：寫固定產出，不呼叫模型，判定 PASS | 無 | — |
| `finalize` | 挑定版本後再處理一次，處理後過關卡；不過就標 fail | 無 | — |
| `output` | 寫 finalize 處理過的版本與審稿紀錄 | 無 | — |
| `fail` | 集合標 fail，寫下原因 | 無 | — |

## 檢查點

「有沒有做」從程式結構推，推不出才看宣告。✅ 只代表有接上，內容是空的也一樣是 ✅。「做對沒有」由測試與評估的結果印證，本檔不寫結果，看 `graphdoc-evidence` 產的 `docflow_inner_routed.evidence.md`。

| 檢查點 | 有沒有做（結構） | 做對沒有（印證） | 依據 | 由誰提供 | 標準出處 |
|---|---|---|---|---|---|
| 12 幻覺 | ❌ 沒接上 | ⚠️ 看印證檔 | 圖上沒有引用查核節點（CitationGate）（型別） | agent-kit | — |
| 1 意圖識別 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 2 實體抽取 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 3 工具呼叫 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 5 短期記憶 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 5b 長期記憶 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 6 規劃 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 7 人機協作 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 8 護欄 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 9 信心分數／轉真人 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 10 可觀測性 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 11 評估 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 4 狀態管理 | ✅ 有接上 | ⚠️ 看印證檔 | StateGraph 的 state 是 DocflowState（接線） | 項目 | — |

## 一、人工宣告來源

| 檔案 | 宣告什麼 |
|---|---|
| `routed.graphdoc.toml` | 產生器設定：prompt、slot、非節點檢查點 |
| `routed.node_labels.toml` | 節點標籤（流程圖上的節點名稱、設計節點代號、菱形的判斷） |

## 二、System Prompt 指紋

只列 sha256 前 16 碼與行數，不印原文。這是登記數，不是掃描數：沒登記的 prompt 不會出現。
評估狀態讀提示詞鎖檔，只有提示詞檔有；模組常數與沒有登記鎖檔時是「—」。

無登記。

## 三、節點 × 檢查點

每一格只說有沒有做（結構）。整個 agent 的結論在前面的「檢查點」。

| 節點 | 歸屬 | 說明 | 讀 | 寫 | 工具 |
|---|---|---|---|---|---|
| `load` | 項目 | Loader 讀進集合，項目全文存進 DocStore；state 只留 id 與 hash | `source` | `collection_hash`（str）、`collection_id`（str）、`error`（str）、`missing_count`（int）、`round`（int）、`status`（str） | — |
| `redact` | 項目 | 逐件遮蔽；回空字串的件略過並記下 id，丟例外（重試用完）就整個集合標 fail，不送原文 | `collection_id` | `error`（str）、`skipped`（dict[str, str]）、`status`（str） | — |
| `group` | 項目 | 把遮蔽後的項目分組 | `collection_id` | `group_ids`（list[str]） | — |
| `select_examples` | 項目 | 挑摘要用的範例並遮蔽；評估模式一律排除本集合 | `collection_id` | `error`（str）、`example_ids`（list[str]）、`status`（str） | — |
| `empty` | 項目 | 沒有任何組：寫固定產出，不呼叫模型，判定 PASS | `collection_id`、`skipped` | `output_id`（str）、`status`（str） | — |
| `summarize` | 項目 | 一組一次模型呼叫寫摘要；內容與設定沒變就沿用上次 | `collection_id`、`collection_hash`、`group_id`、`example_ids` | `group_outputs`（dict[str, str]） | — |
| `combine` | 項目 | 把各組摘要合成一份 | `collection_id`、`collection_hash`、`group_ids`、`group_outputs` | `combined_id`（str） | — |
| `gate` | 項目 | 合併或改寫的產出過關卡；任一阻擋項不過就標 fail，不進抽取與評審 | `collection_id`、`combined_id`、`output_id`、`round` | `error`（str）、`status`（str） | — |
| `extract` | 項目 | 依欄位定義抽值，引文對不回原文的值清空 | `collection_id`、`collection_hash`、`combined_id` | `output_id`（str）、`round`（int） | — |
| `rule_check` | 項目 | 逐條跑規則檢查，結果存 DocStore | `collection_id`、`output_id`、`round` | — | — |
| `judge` | 項目 | 模型照固定步驟逐項評審，結果存 DocStore | `collection_id`、`output_id`、`round` | — | — |
| `aggregate` | 項目 | 彙總這一輪的檢查結果下判定，每輪寫一筆審稿紀錄 | `collection_id`、`output_id`、`round` | `verdict`（str） | — |
| `revise` | 項目 | 只帶不合格項與證據重寫，回到規則檢查 | `collection_id`、`output_id`、`round` | `output_id`（str）、`round`（int） | — |
| `finalize` | 項目 | 挑定版本後再處理一次，處理後過關卡；不過就標 fail | `collection_id` | `error`（str）、`output_id`（str）、`status`（str） | — |
| `output` | 項目 | 寫 finalize 處理過的版本與審稿紀錄 | `collection_id`、`output_id` | `output_id`（str）、`status`（str） | — |
| `fail` | 項目 | 集合標 fail，寫下原因 | `collection_id`、`error` | `error`（str）、`status`（str） | — |

#### 每一格的依據

無。

## 四、不變量

### 4.1 已知違反的不變量

VIOLATED 本身不擋 CI；同一條上次 PASS、這次 VIOLATED 才算回歸，`--check` 會紅。

本次評估 0 條，無 VIOLATED。

### 4.2 不變量報告

沒有不變量檔。

### 4.3 需求覆蓋率

需求文件未宣告，算不出覆蓋率。這不是「全部覆蓋」。

## 五、Slot

無。

## 六、Tool

### 6.1 語意（`@domain_tool(effect=)`）

無。

## 七、錯誤處理

只列宣告與圖讀得到的兩項，不掃 `except`。

沒有 tool。

- graph 外層：未宣告（不是 IntentRouter）
- 節點 retry（`add_node(retry_policy=)`）：無

## 八、LLM 角色

未宣告：項目沒有提供 `llm_roles`。

## 九、護欄政策

未宣告：項目沒有提供 `guardrail_policies`。

## 十、元件圖

agent 不是 `FlowGraphs`，沒有具名 flow 可畫。

## 十一、Intent 設定與 Flow 清單

- Flows：—
- Intent 設定：不是 IntentRouter，無。

## 流程圖

節點名稱與菱形的判斷來自 `routed.node_labels.toml`；沒宣告的節點顯示節點 id，沒宣告的菱形顯示路由函式名。線上的字是 `@route_labels` 的宣告。

```mermaid
flowchart TB
    n0(["開始"])
    n1["docflow.load 載入"]
    n2["docflow.redact 遮蔽"]
    n3["docflow.group 分組"]
    n4["docflow.select_examples 選範例"]
    n5["docflow.empty 空集合產出"]
    n6["docflow.summarize 摘要"]
    n7["docflow.combine 合併"]
    n8["docflow.gate 關卡"]
    n9["docflow.extract 抽取"]
    n10["docflow.rule_check 規則檢查"]
    n11["docflow.judge 模型評審"]
    n12["docflow.aggregate 彙總"]
    n13["docflow.revise 改寫"]
    n14["docflow.finalize 定稿處理"]
    n15["docflow.output 產出"]
    n16["docflow.fail 標失敗"]
    n17(["結束"])
    n0 --> n1
    n1 --> n2
    n3 --> n4
    n5 --> n17
    n6 --> n7
    n7 --> n8
    n9 --> n10
    n10 --> n11
    n11 --> n12
    n13 --> n8
    n15 --> n17
    n16 --> n17
    d0{"遮蔽成功了嗎"}
    n2 --> d0
    d0 -->|"遮蔽完成"| n3
    d0 -->|"遮蔽失敗"| n16
    d1{"有幾組"}
    n4 --> d1
    d1 -->|"每組平行摘要"| n6
    d1 -->|"沒有任何組（含全部被略過）"| n5
    d1 -->|"範例遮蔽失敗"| n16
    d2{"關卡過了嗎"}
    n8 --> d2
    d2 -->|"合併後關卡全過"| n9
    d2 -->|"改寫後關卡全過"| n10
    d2 -->|"關卡有阻擋項不過"| n16
    d3{"判定是什麼"}
    n12 --> d3
    d3 -->|"阻擋項不過、還有改寫輪數"| n13
    d3 -->|"通過或高風險"| n14
    d3 -->|"產出本身失敗"| n16
    d4{"處理後過關卡了嗎"}
    n14 --> d4
    d4 -->|"處理後關卡全過"| n15
    d4 -->|"處理後關卡有阻擋項不過"| n16
```

未宣告標籤的節點：無

未宣告判斷的路由函式：無

## 附錄：原始 LangGraph 圖（xray=1）

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	load(load)
	redact(redact)
	group(group)
	select_examples(select_examples)
	empty(empty)
	summarize(summarize)
	combine(combine)
	gate(gate)
	extract(extract)
	rule_check(rule_check)
	judge(judge)
	aggregate(aggregate)
	revise(revise)
	finalize(finalize)
	output(output)
	fail(fail)
	__end__([<p>__end__</p>]):::last
	__start__ --> load;
	aggregate -.-> fail;
	aggregate -.-> finalize;
	aggregate -.-> revise;
	combine --> gate;
	extract --> rule_check;
	finalize -.-> fail;
	finalize -.-> output;
	gate -.-> extract;
	gate -.-> fail;
	gate -.-> rule_check;
	group --> select_examples;
	judge --> aggregate;
	load --> redact;
	redact -.-> fail;
	redact -.-> group;
	revise --> gate;
	rule_check --> judge;
	select_examples -.-> empty;
	select_examples -.-> fail;
	select_examples -.-> summarize;
	summarize --> combine;
	empty --> __end__;
	fail --> __end__;
	output --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
