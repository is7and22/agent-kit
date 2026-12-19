<!-- 由 dev.graphdoc 產生，請勿手動編輯；改宣告後重跑產生器 -->

# docflow 外層圖：實驗：agent 說明文件

## 一句話

未宣告（設定檔的 `[context]` 沒有 `summary`）。

## 脈絡

```mermaid
flowchart LR
    agent["docflow 外層圖：實驗"]
```

輸入、輸出與外部服務都沒有宣告，也推不出來。

## 階段

標籤檔沒有分區，階段依節點宣告的 `phase`。虛線是迴圈，六角形是分流。

```mermaid
flowchart TB
    s0["實驗"]
    s1{{"準備"}}
    s2["產出"]
    s3["審稿"]
    s4["收尾"]
    s0 -->|"每筆案例平行跑內層圖"| s1
    s1 -->|"每組平行摘要"| s2
    s1 -->|"遮蔽失敗、沒有任何項目，或範例遮蔽失敗"| s4
    s2 --> s3
    s3 -.-> s3
    s3 -->|"通過或高風險、產出本身失敗"| s4
    s4 -.-> s0
```

## 各階段的節點

種類後面標「宣告」的是設定檔寫的，其餘從程式推出來；「無」是推不出也沒宣告。

### 實驗

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `dataset` | 讀帶版本的資料集，案例存 DocStore | 無 | — |
| `experiment` | 逐筆案例對參考答案逐項判定 | 無 | — |
| `report` | 彙整成 dev.eval 形狀的報告 | 無 | — |

### 準備

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `run:load` | Loader 讀進集合，項目全文存進 DocStore；state 只留 id 與 hash | 無 | — |
| `run:redact` | 逐件遮蔽；丟例外或回空字串就整個集合標 fail，不送原文 | 無 | — |
| `run:group` | 把遮蔽後的項目分組 | 無 | — |
| `run:select_examples` | 挑摘要用的範例並遮蔽；評估模式一律排除本集合 | 無 | — |

### 產出

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `run:summarize` | 一組一次模型呼叫寫摘要；內容與設定沒變就沿用上次 | 模型 | `docflow.summarize` |
| `run:combine` | 把各組摘要合成一份 | 模型 | `docflow.combine` |
| `run:extract` | 依欄位定義抽值，引文對不回原文的值清空 | 模型 | `docflow.extract` |

### 審稿

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `run:rule_check` | 逐條跑規則檢查，結果存 DocStore | 無 | — |
| `run:judge` | 模型照固定步驟逐項評審，結果存 DocStore | 模型 | `docflow.judge` |
| `run:aggregate` | 彙總這一輪的檢查結果下判定，每輪寫一筆審稿紀錄 | 無 | — |
| `run:revise` | 只帶不合格項與證據重寫，回到規則檢查 | 模型 | `docflow.revise` |

### 收尾

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `run:output` | 選分數最好的一版，寫產出與審稿紀錄 | 無 | — |
| `run:fail` | 集合標 fail，寫下原因 | 無 | — |

## 檢查點

「有沒有做」從程式結構推，推不出才看宣告。✅ 只代表有接上，內容是空的也一樣是 ✅。「做對沒有」由測試與評估的結果印證，本檔不寫結果，看 `graphdoc-evidence` 產的 `docflow_experiment.evidence.md`。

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
| 4 狀態管理 | ✅ 有接上 | ⚠️ 看印證檔 | StateGraph 的 state 是 ExperimentState（接線） | 項目 | — |

## 一、人工宣告來源

| 檔案 | 宣告什麼 |
|---|---|
| `experiment.graphdoc.toml` | 產生器設定：prompt、slot、非節點檢查點 |
| `experiment.node_labels.toml` | 節點標籤（流程圖上的節點名稱、設計節點代號、菱形的判斷） |

## 二、System Prompt 指紋

只列 sha256 前 16 碼與行數，不印原文。這是登記數，不是掃描數：沒登記的 prompt 不會出現。
評估狀態讀提示詞鎖檔，只有提示詞檔有；模組常數與沒有登記鎖檔時是「—」。

無登記。

## 三、節點 × 檢查點

每一格只說有沒有做（結構）。整個 agent 的結論在前面的「檢查點」。

| 節點 | 歸屬 | 說明 | 讀 | 寫 | 工具 |
|---|---|---|---|---|---|
| `dataset` | 項目 | 讀帶版本的資料集，案例存 DocStore | `dataset_path` | `case_ids`（list[str]）、`dataset_hash`（str）、`dataset_version`（str） | — |
| `experiment` | 項目 | 逐筆案例對參考答案逐項判定 | `case_ids` | `compared_ids`（list[str]） | — |
| `report` | 項目 | 彙整成 dev.eval 形狀的報告 | `case_ids`、`dataset_version`、`dataset_hash` | `passed`（int）、`report_path`（str）、`run_tag`（str）、`total`（int） | — |
| `run:load` | 項目 | Loader 讀進集合，項目全文存進 DocStore；state 只留 id 與 hash | `source` | `collection_hash`（str）、`collection_id`（str）、`error`（str）、`missing_count`（int）、`round`（int）、`status`（str） | — |
| `run:redact` | 項目 | 逐件遮蔽；丟例外或回空字串就整個集合標 fail，不送原文 | `collection_id` | `error`（str）、`status`（str） | — |
| `run:group` | 項目 | 把遮蔽後的項目分組 | `collection_id` | `group_ids`（list[str]） | — |
| `run:select_examples` | 項目 | 挑摘要用的範例並遮蔽；評估模式一律排除本集合 | `collection_id` | `error`（str）、`example_ids`（list[str]）、`status`（str） | — |
| `run:summarize` | 項目 | 一組一次模型呼叫寫摘要；內容與設定沒變就沿用上次 | `collection_id`、`collection_hash`、`group_id`、`example_ids` | `group_outputs`（dict[str, str]） | — |
| `run:combine` | 項目 | 把各組摘要合成一份 | `collection_id`、`collection_hash`、`group_ids`、`group_outputs` | `combined_id`（str） | — |
| `run:extract` | 項目 | 依欄位定義抽值，引文對不回原文的值清空 | `collection_id`、`collection_hash`、`combined_id` | `output_id`（str）、`round`（int） | — |
| `run:rule_check` | 項目 | 逐條跑規則檢查，結果存 DocStore | `collection_id`、`output_id`、`round` | — | — |
| `run:judge` | 項目 | 模型照固定步驟逐項評審，結果存 DocStore | `collection_id`、`output_id`、`round` | — | — |
| `run:aggregate` | 項目 | 彙總這一輪的檢查結果下判定，每輪寫一筆審稿紀錄 | `collection_id`、`output_id`、`round` | `verdict`（str） | — |
| `run:revise` | 項目 | 只帶不合格項與證據重寫，回到規則檢查 | `collection_id`、`output_id`、`round` | `output_id`（str）、`round`（int） | — |
| `run:output` | 項目 | 選分數最好的一版，寫產出與審稿紀錄 | `collection_id` | `output_id`（str）、`status`（str） | — |
| `run:fail` | 項目 | 集合標 fail，寫下原因 | `collection_id`、`error` | `error`（str）、`status`（str） | — |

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

節點名稱與菱形的判斷來自 `experiment.node_labels.toml`；沒宣告的節點顯示節點 id，沒宣告的菱形顯示路由函式名。線上的字是 `@route_labels` 的宣告。

```mermaid
flowchart TB
    n0(["開始"])
    n1["docflow.dataset 讀資料集"]
    subgraph n2["docflow.run 跑內層圖"]
        n3(["開始"])
        n4["docflow.load 載入"]
        n5["docflow.redact 遮蔽"]
        n6["docflow.group 分組"]
        n7["docflow.select_examples 選範例"]
        n8["docflow.summarize 摘要"]
        n9["docflow.combine 合併"]
        n10["docflow.extract 抽取"]
        n11["docflow.rule_check 規則檢查"]
        n12["docflow.judge 模型評審"]
        n13["docflow.aggregate 彙總"]
        n14["docflow.revise 改寫"]
        n15["docflow.output 產出"]
        n16["docflow.fail 標失敗"]
        n17(["結束"])
        n3 --> n4
        n4 --> n5
        n6 --> n7
        n8 --> n9
        n9 --> n10
        n10 --> n11
        n11 --> n12
        n12 --> n13
        n14 --> n11
        n15 --> n17
        n16 --> n17
        d0{"遮蔽成功了嗎"}
        n5 --> d0
        d0 -->|"遮蔽完成"| n6
        d0 -->|"遮蔽失敗"| n16
        d1{"有幾組"}
        n7 --> d1
        d1 -->|"每組平行摘要"| n8
        d1 -->|"沒有任何項目，或範例遮蔽失敗"| n16
        d2{"判定是什麼"}
        n13 --> d2
        d2 -->|"阻擋項不過、還有改寫輪數"| n14
        d2 -->|"通過或高風險"| n15
        d2 -->|"產出本身失敗"| n16
    end
    n18["docflow.experiment 對照參考答案"]
    n19["docflow.report 彙整報告"]
    n20(["結束"])
    n0 --> n1
    n2 --> n18
    n18 --> n19
    n19 --> n20
    d3{"有幾筆案例"}
    n1 --> d3
    d3 -->|"每筆案例平行跑內層圖"| n2
    d3 -->|"資料集是空的"| n18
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
	dataset(dataset)
	experiment(experiment)
	report(report)
	__end__([<p>__end__</p>]):::last
	__start__ --> dataset;
	dataset -.-> experiment;
	dataset -.-> run\3aload;
	experiment --> report;
	run\3a__end__ --> experiment;
	report --> __end__;
	subgraph run
	run\3aload(load)
	run\3aredact(redact)
	run\3agroup(group)
	run\3aselect_examples(select_examples)
	run\3asummarize(summarize)
	run\3acombine(combine)
	run\3aextract(extract)
	run\3arule_check(rule_check)
	run\3ajudge(judge)
	run\3aaggregate(aggregate)
	run\3arevise(revise)
	run\3aoutput(output)
	run\3afail(fail)
	run\3a__end__(<p>__end__</p>)
	run\3aaggregate -.-> run\3afail;
	run\3aaggregate -.-> run\3aoutput;
	run\3aaggregate -.-> run\3arevise;
	run\3acombine --> run\3aextract;
	run\3aextract --> run\3arule_check;
	run\3agroup --> run\3aselect_examples;
	run\3ajudge --> run\3aaggregate;
	run\3aload --> run\3aredact;
	run\3aredact -.-> run\3afail;
	run\3aredact -.-> run\3agroup;
	run\3arevise --> run\3arule_check;
	run\3arule_check --> run\3ajudge;
	run\3aselect_examples -.-> run\3afail;
	run\3aselect_examples -.-> run\3asummarize;
	run\3asummarize --> run\3acombine;
	run\3afail --> run\3a__end__;
	run\3aoutput --> run\3a__end__;
	end
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
