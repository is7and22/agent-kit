"""`dev.chat.declare`：宣告介面。

## 共同主張：宣告，不是偵測

> 屬性由**程式碼自己宣告**，不由工具事後掃描猜測。

偵測式做法有三個結構性缺陷，每一個都是靜默的：

1. **漏一種寫法就靜默失效。** 換個呼叫方式、多包一層 helper，掃描器就抓不到了。
2. **「掃不到」與「確實沒有」長得一模一樣。** 偵測結果為空時分不出是真的沒有，
   還是掃描器壞了。
3. **讀程式碼的人看不到約束存在。** 約束住在掃描器裡，作者在自己的檔案裡看不到
   線索，於是漏掉是預設結果。

宣告貼在做那件事的程式碼上，打開檔案就看得到；漏了就在建構期失敗。例如
`domain_tool` 的 `effect` 沒有預設值，漏寫直接 `TypeError`；`text_reply` 有建構期
哨兵 `assert_collectable()`，收集機制被上游改壞時 agent 組裝當下就 raise。

### 邊界

介面保證「**有宣告**」，不保證「**宣告為真**」。在一個實際會寫入的 tool 上寫
`effect=Effect.READ` 結構上完全合法，那是內容說謊，不在這套機制的射程內。

## 分工

| 宣告 | 貼在哪 | 宣告了什麼 | 漏掉會怎樣 |
|---|---|---|---|
| `@implements(Checkpoint.…)` | 節點函式 / method / class | 這段程式碼扮演哪個檢查點面向 | 總覽表上該面向列為未涵蓋 |
| `@domain_tool(effect=…)` | 每個 tool | 這個 tool 的副作用類別 | `TypeError`，tool 定義直接失敗 |
| `@text_reply_node` | 不呼叫 LLM 的樣板回覆節點 | 這個節點的 AIMessage 要由 SSE 層手動發 | 該節點回覆**靜默不送給使用者** |
| `@llm_reply_node` | 呼叫 LLM 且輸出給使用者看的節點 | 這個節點的 token stream 要串給使用者 | 回覆不送出；**不貼才是安全的預設**，見該模組 |
| `@flywheel_signal(子類…)` | 會送出系統訊號的節點 | 這個節點可能送出哪幾種系統訊號 | 送出的子類未宣告或宣告了沒送出：`check_flywheel_signals` 紅 |
| `GraphIntrospectable` | agent 類別（結構性符合即可） | 圖的中立描述（節點、邊、flow 名） | 文件產生器降級 |
| `FlowGraphs` | agent 類別（結構性符合即可） | 各 flow 與整張的已編譯 LangGraph 圖 | 文件產生器不畫元件圖；agent 本身是已編譯圖時仍畫原始圖 |

## 匯出策略：只從這裡 import

使用端一律寫：

    from dev.chat.declare import Checkpoint, implements, domain_tool, Effect

這些對使用者是一組介面；檔案層級的切分是實作細節，哪天拆檔或合併，使用端不該
跟著改。
"""
from __future__ import annotations

# 檢查點宣告與 `domain_tool` 定義在中立層 `dev.contracts`（它們適用於任何 agent，
# 不分對話或批次）。這裡 re-export，**不是複製**：定義只有一份。
from dev.contracts import (
    CHECKPOINT_IDS,
    CHECKPOINT_LABELS,
    Checkpoint,
    implements,
)
from dev.contracts import Effect, domain_tool
from dev.chat.declare.flywheel_signal import (
    assert_flywheel_signals,
    check_flywheel_signals,
    emit_flywheel_signal,
    flywheel_signal,
)
from dev.chat.declare.graph_introspection import FlowGraphs, GraphIntrospectable
from dev.chat.declare.llm_reply import (
    collect_llm_reply_nodes,
    llm_reply_node,
)
from dev.chat.declare.text_reply import (
    assert_collectable,
    collect_text_reply_nodes,
    text_reply_node,
)

__all__ = [
    # checkpoint_declaration —— 宣告 12 檢查點面向
    "CHECKPOINT_IDS",
    "CHECKPOINT_LABELS",
    "Checkpoint",
    "implements",
    # domain_tool —— 宣告 tool 副作用
    "Effect",
    "domain_tool",
    # text_reply —— 宣告需手動發文字的節點
    "assert_collectable",
    "collect_text_reply_nodes",
    "text_reply_node",
    # llm_reply —— 宣告 LLM token stream 要給使用者看的節點（白名單，fail closed）
    "collect_llm_reply_nodes",
    "llm_reply_node",
    # flywheel_signal —— 宣告節點會送出的系統訊號子類，與「宣告了卻沒送出」的驗證
    "assert_flywheel_signals",
    "check_flywheel_signals",
    "emit_flywheel_signal",
    "flywheel_signal",
    # graph_introspection —— 宣告 agent 對稽核產生器的介面
    "FlowGraphs",
    "GraphIntrospectable",
]
