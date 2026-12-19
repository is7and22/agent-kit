<!-- 由 dev.graphdoc 產生，請勿手動編輯；改宣告後重跑產生器 -->

# 範例助手（帶標籤）：agent 說明文件

## 一句話

未宣告（設定檔的 `[context]` 沒有 `summary`）。

## 脈絡

```mermaid
flowchart LR
    agent["範例助手（帶標籤）"]
    i0(["使用者訊息"])
    i0 --> agent
    o0(["回答"])
    agent --> o0
    x0("lookup_item")
    agent <--> x0
    x1("submit_item")
    agent <--> x1
```

| 類別 | 名稱 | 說明 |
|---|---|---|
| 輸入 | 使用者訊息 | 對話的一則訊息 |
| 輸出 | 回答 | 回給使用者的訊息 |
| 外部服務 | lookup_item | — |
| 外部服務 | submit_item | — |

## 階段

標籤檔沒有分區，階段依 flow：進 flow 之前、每個 flow、離開 flow 之後。虛線是迴圈，六角形是分流。

```mermaid
flowchart TB
    s0{{"分流"}}
    s1["申請流程"]
    s2["閒聊"]
    s3["收尾"]
    s0 --> s1
    s0 --> s2
    s1 --> s3
    s2 --> s3
```

## 各階段的節點

種類後面標「宣告」的是設定檔寫的，其餘從程式推出來；「無」是推不出也沒宣告。

### 分流

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `intercept_turn` | 攔截檢查 | 無 | — |
| `intercept_reply` | 攔截回覆 | 規則 | — |
| `classify_intent` | 判斷意圖 | 無 | — |

### 申請流程

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `request:collect` | 從這一輪的話抽出品項 | 工具 | — |
| `request:ask_missing` | 問還缺的欄位 | 無 | — |
| `request:confirm` | 送出前請使用者確認 | 無 | — |
| `request:submit` | 確認後送出申請 | 工具 | — |

### 閒聊

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `chat:reply` | 固定回覆 | 規則 | — |

### 收尾

| 節點 | 做什麼 | 種類 | 提示詞 |
|---|---|---|---|
| `confirm_client_tool_calls` | 確認寫入動作 | 規則 | — |

## 檢查點

「有沒有做」從程式結構推，推不出才看宣告。✅ 只代表有接上，內容是空的也一樣是 ✅。「做對沒有」由測試與評估的結果印證，本檔不寫結果，看 `graphdoc-evidence` 產的 `sample_agent_labeled.evidence.md`。

| 檢查點 | 有沒有做（結構） | 做對沒有（印證） | 依據 | 由誰提供 | 標準出處 |
|---|---|---|---|---|---|
| 1 意圖識別 | ❌ 沒接上 | ⚠️ 看印證檔 | IntentRouter 沒有注入 intent_classifier，不分類（接線） | agent-kit | — |
| 9 信心分數／轉真人 | ❌ 沒接上 | ⚠️ 看印證檔 | IntentRouter 沒有注入 intent_classifier，不分類（接線） | agent-kit | — |
| 12 幻覺 | ❌ 沒接上 | ⚠️ 看印證檔 | 圖上沒有引用查核節點（CitationGate）（型別） | agent-kit | — |
| 2 實體抽取 | ⚠️ 宣告，未由結構保證 | ⚠️ 看印證檔 | 只有節點上的宣告 | — | — |
| 7 人機協作 | ⚠️ 宣告，未由結構保證 | ⚠️ 看印證檔 | interrupt() 是執行期呼叫，圖上看不出 | — | — |
| 8 護欄 | ⚠️ 宣告，未由結構保證 | ⚠️ 看印證檔 | 節點自己宣告是 confirm-before-write 的執行點 | — | — |
| 5b 長期記憶 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 6 規劃 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 10 可觀測性 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 11 評估 | ⚠️ 未宣告 | ⚠️ 看印證檔 | 推不出，也沒有宣告 | — | — |
| 3 工具呼叫 | ✅ 有接上 | ⚠️ 看印證檔 | 節點拿到工具（ToolNode 或 grant_tools）（接線） | agent-kit | — |
| 4 狀態管理 | ✅ 有接上 | ⚠️ 看印證檔 | StateGraph 的 state 是 ChatState（接線） | 項目 | — |
| 5 短期記憶 | ✅ 有接上 | ⚠️ 看印證檔 | 圖編進了注入的 checkpointer（產生文件時是建圖 hook 給的）（接線） | 項目 | — |

## 一、人工宣告來源

| 檔案 | 宣告什麼 |
|---|---|
| `graphdoc.toml` | 產生器設定：prompt、slot、非節點檢查點 |
| `node_labels.toml` | 節點標籤（流程圖上的節點名稱、設計節點代號、菱形的判斷） |

## 二、System Prompt 指紋

只列 sha256 前 16 碼與行數，不印原文。這是登記數，不是掃描數：沒登記的 prompt 不會出現。
評估狀態讀提示詞鎖檔，只有提示詞檔有；模組常數與沒有登記鎖檔時是「—」。

無登記。

## 三、節點 × 檢查點

每一格只說有沒有做（結構）。整個 agent 的結論在前面的「檢查點」。

| 節點 | 歸屬 | 說明 | 讀 | 寫 | 工具 | 1 意圖識別 | 2 實體抽取 | 3 工具呼叫 | 7 人機協作 | 8 護欄 | 9 信心分數／轉真人 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `intercept_turn` | kit | 攔截檢查 | — | — | — | — | — | — | — | ❌ 沒接上 | — |
| `intercept_reply` | kit | 攔截回覆 | — | — | — | — | — | — | — | — | — |
| `classify_intent` | kit | 判斷意圖 | — | — | — | ❌ 沒接上 | — | — | — | — | ❌ 沒接上 |
| `confirm_client_tool_calls` | kit | 確認寫入動作 | — | — | — | — | — | — | — | — | — |
| `request:collect` | 項目 | 從這一輪的話抽出品項 | `messages` | `form_slots`（dict） | `lookup_item` | — | ⚠️ 宣告，未由結構保證 | ✅ 有接上 | — | — | — |
| `request:ask_missing` | 項目 | 問還缺的欄位 | — | `messages`（list） | — | — | — | — | — | — | — |
| `request:confirm` | 項目 | 送出前請使用者確認 | `form_slots` | — | — | — | — | — | ⚠️ 宣告，未由結構保證 | ⚠️ 宣告，未由結構保證 | — |
| `request:submit` | 項目 | 確認後送出申請 | `form_slots` | `messages`（list） | `submit_item` | — | — | ✅ 有接上 | — | — | — |
| `chat:reply` | kit | 閒聊 | — | — | — | — | — | — | — | — | — |

#### 每一格的依據

| 節點 | 檢查點 | 依據 |
|---|---|---|
| `intercept_turn` | 8 護欄 | IntentRouter 沒有注入 turn_interceptors，攔截節點什麼都不攔 |
| `classify_intent` | 1 意圖識別 | IntentRouter 沒有注入 intent_classifier，不分類 |
| `classify_intent` | 9 信心分數／轉真人 | IntentRouter 沒有注入 intent_classifier，不分類 |
| `request:collect` | 2 實體抽取 | 只有節點上的宣告 |
| `request:collect` | 3 工具呼叫 | 節點拿到工具（ToolNode 或 grant_tools） |
| `request:confirm` | 7 人機協作 | interrupt() 是執行期呼叫，圖上看不出 |
| `request:confirm` | 8 護欄 | 節點自己宣告是 confirm-before-write 的執行點 |
| `request:submit` | 3 工具呼叫 | 節點拿到工具（ToolNode 或 grant_tools） |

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

| Tool | 副作用 | 使用節點 |
|---|---|---|
| `lookup_item` | 未宣告 | `request:collect` |
| `submit_item` | 未宣告 | `request:submit` |

### 6.2 契約（args schema）

| Tool | Args | Required | 說明 |
|---|---|---|---|
| `lookup_item` | — | — | tool 目錄裡沒有這個名稱，讀不到它的宣告 |
| `submit_item` | — | — | tool 目錄裡沒有這個名稱，讀不到它的宣告 |

## 七、錯誤處理

只列宣告與圖讀得到的兩項，不掃 `except`。

| 失敗點 | 例外 | 參數驗證失敗 |
|---|---|---|
| `lookup_item`（tool） | 未宣告 | 未宣告 |
| `submit_item`（tool） | 未宣告 | 未宣告 |

- graph 外層：IntentRouter：事件串流最外層捕捉例外，送出 error 事件收尾
- 節點 retry（`add_node(retry_policy=)`）：無

## 八、LLM 角色

未宣告：項目沒有提供 `llm_roles`。

## 九、護欄政策

未宣告：項目沒有提供 `guardrail_policies`。

## 十、元件圖

### `request`

```mermaid
flowchart TB
    N_request_collect["collect<br/>收集<br/>→ lookup_item（未宣告）"]
    N_request_ask_missing["ask_missing<br/>追問"]
    N_request_confirm["confirm<br/>確認"]
    N_request_submit["submit<br/>送出<br/>→ submit_item（未宣告）"]
    N_request_collect -.->|"missing"| N_request_ask_missing
    N_request_collect -.->|"ready"| N_request_confirm
    N_request_confirm --> N_request_submit
    N_request_ask_missing --> N_END
    N_request_submit --> N_END
    N_END(["離開 flow"])
```

### `chat`

```mermaid
flowchart TB
    N_chat_reply["reply<br/>閒聊"]
    N_chat_reply --> N_END
    N_END(["離開 flow"])
```

## 十一、Intent 設定與 Flow 清單

- Flows：`request`、`chat`
- Default flow：`chat`
- 信心門檻 0.5；後備 margin 門檻 0.05；表單內離開門檻 0.78（margin 0.1）
- LLM 後備分類器：無

## 流程圖

節點名稱與菱形的判斷來自 `node_labels.toml`；沒宣告的節點顯示節點 id，沒宣告的菱形顯示路由函式名。線上的字是 `@route_labels` 的宣告。

```mermaid
flowchart TB
    n0(["開始"])
    n1["N0 攔截檢查"]
    n2["N0 攔截回覆"]
    n3["判斷意圖"]
    n4["確認寫入動作"]
    subgraph n5["N1 申請流程"]
        n6(["開始"])
        n7["N1 收集欄位"]
        n8["request:ask_missing"]
        n9["確認 #quot;送出#quot; #lt;假#gt;"]
        n10["送出<br/>申請"]
        n11(["結束"])
        n6 --> n7
        n8 --> n11
        n9 --> n10
        n10 --> n11
        d0{"欄位齊了嗎？"}
        n7 --> d0
        d0 -->|"欄位齊了"| n9
        d0 -->|"還缺欄位"| n8
    end
    subgraph n12["閒聊"]
        n13(["開始"])
        n14["固定回覆"]
        n15(["結束"])
        n13 --> n14
        n14 --> n15
    end
    n16(["結束"])
    n0 --> n1
    n2 --> n16
    n4 --> n16
    d1{"要攔截嗎"}
    n1 --> d1
    d1 -->|"這句被攔截（例：高風險訊息）"| n2
    d1 -->|"沒有攔截"| n3
    d2{"使用者要做什麼"}
    n3 --> d2
    d2 --> n5
    d2 --> n12
    d3{"route_after_flow"}
    n5 --> d3
    d3 --> n4
    d3 --> n16
    d4{"route_after_flow"}
    n12 --> d4
    d4 --> n4
    d4 --> n16
```

未宣告標籤的節點：`request:ask_missing`

未宣告判斷的路由函式：`route_after_flow`

## 附錄：原始 LangGraph 圖（xray=1）

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	intercept_turn(intercept_turn)
	intercept_reply(intercept_reply)
	classify_intent(classify_intent)
	confirm_client_tool_calls(confirm_client_tool_calls)
	__end__([<p>__end__</p>]):::last
	__start__ --> intercept_turn;
	chat\3areply -.-> __end__;
	chat\3areply -.-> confirm_client_tool_calls;
	classify_intent -.-> chat\3areply;
	classify_intent -.-> request\3acollect;
	intercept_turn -. &nbsp;not_intercepted&nbsp; .-> classify_intent;
	intercept_turn -. &nbsp;intercepted&nbsp; .-> intercept_reply;
	request\3a__end__ -.-> __end__;
	request\3a__end__ -.-> confirm_client_tool_calls;
	confirm_client_tool_calls --> __end__;
	intercept_reply --> __end__;
	subgraph request
	request\3acollect(collect)
	request\3aask_missing(ask_missing)
	request\3aconfirm(confirm)
	request\3asubmit(submit)
	request\3a__end__(<p>__end__</p>)
	request\3acollect -. &nbsp;missing&nbsp; .-> request\3aask_missing;
	request\3acollect -. &nbsp;ready&nbsp; .-> request\3aconfirm;
	request\3aconfirm --> request\3asubmit;
	request\3aask_missing --> request\3a__end__;
	request\3asubmit --> request\3a__end__;
	end
	subgraph chat
	chat\3areply(reply)
	end
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
