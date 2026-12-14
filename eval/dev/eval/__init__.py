"""`dev.eval`：評估裝置的通用機制（案例載入、比對、結果組裝）。

## 葉節點

不 import 任何 `dev.chat` 或項目模組。這裡只認識兩種純資料：`case`（評估集裡的
一筆，`dict`）與 `observations`（`EvalAdapter.run_case()` 的回傳值，`list[dict]`）。
怎麼把一句文字變成 observations（建圖、跑對話、推導事件）是項目的事，由
`ports.EvalAdapter` 定義形狀，項目自己實作。

接縫落在「case dict → observations dict list」這個純資料邊界，而不是「通用表單
事件 vs 項目事件」：事件推導概念上通用，但推導邏輯綁在項目的 state 形狀上，硬切
只會讓 `dev.eval` 也得認得那個形狀。

## 內容

| 模組 | 做什麼 |
|---|---|
| `ports` | `EvalAdapter` Protocol，項目要實作的介面 |
| `comparator` | 純比對邏輯（`expected_output` vs 觀察值），不跑任何 graph |
| `events` | 事件名稱詞彙表，`EvalAdapter` 回報的事件名必須先登記 |
| `cases` | 案例載入與版本解析（`cases.v{n}.json` 挑最大版本號） |
| `canonicalize` | 案例集的決定性序列化與雜湊 |
| `harness` | 通用編排：載入案例、呼叫 adapter、比對、組裝基礎報告；`run_cases` 跑不在檔案裡的案例 |
| `recorded` | 讀對話紀錄裡「已收」的評估案例，轉成上面的案例格式 |
| `run_tag` | 結果檔名與 experiment 名稱共用的唯一 tag |
| `langfuse_sync` | 與 Langfuse dataset 的同步（選用安裝 `dev-eval[langfuse]`） |
| `langfuse_experiment` | 把既有結果連回 Langfuse Experiments（選用安裝） |

`langfuse_sync`、`langfuse_experiment` 不在這裡 import：沒裝 langfuse 時，
`import dev.eval` 與其他模組都要能用。
"""
from __future__ import annotations
