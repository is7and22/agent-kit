# dev-trace

問 agent 一句之後，從 OpenObserve 印一份固定格式的摘要：走了哪些節點、呼叫模型幾次、token、各段耗時、工具呼叫、有沒有錯。Langfuse 與 OpenObserve 的畫面給人深入查單筆用；這支工具給「每問一句看一眼」用。

- 唯讀：只呼叫 OpenObserve 的 search API，不寫入任何東西
- 不呼叫 LLM：同一筆查兩次輸出一樣
- kit 不認得任何項目：主機、org、服務名稱、認證都由項目給

## 用法

```sh
export OPENOBSERVE_URL=http://localhost:5080
export OPENOBSERVE_ORG=my-org
export OPENOBSERVE_AUTH="Basic ..."          # 或 OPENOBSERVE_USER、OPENOBSERVE_PASSWORD
export DEV_TRACE_SERVICE=my-agent            # --latest 只找這個服務

dev-trace --latest                           # 最近 30 分鐘內最新的一次提問
dev-trace --latest --minutes 5
dev-trace 0af7651916cd43dd8448eb211c80319c   # 指定 trace id，往前找 7 天（--lookback-days）
dev-trace --latest --labels docs/agent/node_labels.toml --langfuse-project <project id>
dev-trace --latest --json                    # 同樣欄位，給測試或其他工具用
```

| 參數 | 環境變數 | 說明 |
|---|---|---|
| `--url` | `OPENOBSERVE_URL` | OpenObserve 位址（必填） |
| `--org` | `OPENOBSERVE_ORG` | org（必填） |
| `--stream` | `OPENOBSERVE_STREAM` | trace stream，預設 `default` |
| | `OPENOBSERVE_AUTH` | 完整的 Authorization 標頭值；沒有就用 `OPENOBSERVE_USER`、`OPENOBSERVE_PASSWORD` 組 Basic |
| `--service` | `DEV_TRACE_SERVICE` | `--latest` 只找這個服務 |
| `--labels` | `DEV_TRACE_NODE_LABELS` | graphdoc 的節點標籤檔；給了顯示標籤與設計代號，沒給顯示節點 id |
| `--langfuse-project` | `LANGFUSE_PROJECT_ID` | 有給才印 Langfuse 網址 |
| `--langfuse-host` | `LANGFUSE_BASE_URL`、`LANGFUSE_HOST` | 預設 Langfuse Cloud |
| `--utc` | | 時間用 UTC 顯示，預設本機時區 |

密碼不開命令列參數，免得留在 shell 歷史。

結束碼：0 印出摘要；1 找不到（時間窗內沒有提問、trace id 撈不到、trace 裡沒有 invoke_agent），只印原因、不印空摘要；2 設定或連線錯誤。

## 輸出

```text
時間      2026-01-01 08:00:00.000+08:00
trace id  0af7651916cd43dd8448eb211c80319c
總耗時    175.4 ms（invoke_agent 根 1 個）；整條 trace 225.0 ms、108 個 span

節點（依開始時間）：9 個
     +6.7 ms  N0 攔截檢查  2.4 ms
     +7.7 ms    ↳ 要攔截嗎  1.0 ms
     ...
模型呼叫：1 次
  1. demo-model-large  輸入 451 / 輸出 9 / 合計 460 tokens  97.1 ms（閘道 92.5 ms）  於 ask:ask:model
  合計  輸入 451 / 輸出 9 / 合計 460 tokens  97.1 ms

工具呼叫：1 次
其他 MCP 請求：4 次
錯誤：無
不在 invoke_agent 子樹的 span：67 個
網址
```

完整的例子見 `tests/golden/`。欄位順序固定：時間、trace id、總耗時；節點；模型呼叫；工具呼叫；其他 MCP 請求；錯誤；不在子樹的 span；網址。

## 讀哪些 span

自動埋點產的 span，各 LangGraph agent 都一樣：

| 摘要裡的 | span |
|---|---|
| 一次提問 | `invoke_agent <agent>`，祖先裡沒有另一個 invoke_agent 的那個（子圖也會產 invoke_agent） |
| 節點 | `execute_task <節點>`。子圖裡的節點 id 是 `flow:node`，同 graphdoc；名稱等於 agent 名稱的是子圖外殼，略過。LangChain middleware 的節點（`<名字>.before_model` 這類）在 `--json` 多帶 `"layer": "technical"` |
| 路由函式（`↳`） | 掛在節點底下的 `execute_task`：條件邊在節點之後跑 |
| 模型呼叫 | `gen_ai.operation.name` 是 chat 一類的最外層 span；token 讀 `gen_ai.usage.*`。底下那個 chat span 是模型閘道，只算耗時、不重複計次 |
| 工具呼叫 | `mcp.method.name = tools/call` 或 `execute_tool` 的最外層 span（agent 等它的時間）。標籤檔有 `[tools.<名字>]` 時 `--json` 多帶 `label` |
| 其他 MCP 請求 | server/discover、tools/list 這類，依方法合計 |
| 錯誤 | `span_status = ERROR`，訊息取 status message、exception 事件、HTTP 狀態碼 |

項目接了 kit 的 `NodeObserver`（`chat/README.md`「節點 span 的判斷欄位」）時，多讀這些欄位，有才印：

| 欄位 | 摘要裡 |
|---|---|
| `kit_node_outcome`、`kit_queue_duration_ms`、`error_type`、`kit_node_retries` | 節點行改成 `排隊 3500.0 ms / 執行 4.0 ms  success`；失敗多印例外類別名，重試過多印次數；沒有排入時間的排隊印 `—`。`--json` 的節點多帶 `outcome`、`queue_ms`、`error_type`、`retries` |
| `kit_llm_time_to_first_token_ms` | 模型呼叫的耗時後多印 `（首字 640.0 ms）`；`--json` 多帶 `ttft_ms` |
| `kit_correlation_id` | trace id 下多一行 `關聯編號`；`--json` 多帶 `correlation_id` |

沒接的項目輸出跟以前一樣。

一律用同一個 trace id 撈全部 span 再算，不只走 invoke_agent 子樹：HTTP 入口、graph 之前連 MCP 的 span 不在子樹裡。不在子樹的另列一段；模型、工具、錯誤若落在子樹外，標「（子樹外）」。

## 時間單位

OpenObserve 的 `start_time`、`end_time` 是奈秒，`duration` 是微秒；search API 的時間窗與畫面網址的 `from`、`to` 是微秒。Langfuse 網址的 `timestamp` 是 ISO 8601（UTC）。換錯不會報錯，只會開到空的頁面，所以換算都在 `spans.py` 與 `summary.py` 裡，測試比對網址。

## 從程式呼叫

```python
from dev.trace import Links, OpenObserve, fetch_trace, render_text, summarize

api = OpenObserve(url, org, authorization)
spans = fetch_trace(api, stream="default", trace_id=trace_id, start_us=start_us, end_us=end_us)
summary = summarize(spans, links=Links(openobserve_url=url, org=org))
print(render_text(summary, tz=UTC))
```

`fetch_trace`、`latest_trace_id` 吃任何有 `search(sql, *, start_us, end_us, offset, size)` 的物件，測試用替身。
