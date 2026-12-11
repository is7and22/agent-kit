---
type: ticket
status: closed
session: backend-ak-langfuse-api
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-11T16:32:19
closed_at: 2026-12-11T16:39:35
closed_sha: 8d8251f
---
# eval 的 Langfuse 兩個模組在 Cloud 上還能不能用：查清楚、寫測試釘住現況

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`eval/` 子套件的 `dev.eval.langfuse_experiment`、`dev.eval.langfuse_sync` 與它們的測試、`eval/README.md`；其他子套件不動
契約：不用改，本單只查與補測試；要改公開介面先停下回報
對應：賦能（使用者看不到：開發用的評估工具）
風險：低（只動 dev 群組的評估工具，不碰任何 agent 執行路徑）
舊版 app 相容：不適用，函式庫

## 一句話

一個引用 agent-kit 的項目回報：Langfuse Cloud 在 2026-11-16 移除了 v3 的 dataset run API（`/api/public/datasets/{name}/runs` 回 410），experiment 改由 OTel 屬性合成（Langfuse 文件「Experiments via OpenTelemetry」）；舊的 `dataset-run-items` 寫得進去，但新的 experiment 畫面讀不到。agent-kit 的兩個 Langfuse 模組可能受影響。這張單查清楚各自壞了沒、壞在哪，用測試把現況釘住，回報修法選項。

authorized: 「agent-kit 查 Langfuse API 這個也派」（2026-12-11 16:33，使用者對 mini-16，回進度表「agent-kit 查 Langfuse API：Langfuse Cloud 拿掉了一個 API，有兩個同步功能可能失效」）

## 資訊與規則

- 查的對象：兩個模組各自呼叫的 Langfuse API 與 SDK 方法，逐一對照 Langfuse 現行文件與 changelog（附連結與日期），標出「仍可用／已移除／可用但新畫面讀不到」
- 回報的項目另指出一點：`langfuse_experiment` 用 SDK 的 `run_experiment`，experiment item 連到的是 SDK 自己建的 trace，不是被評的 agent 那一筆 trace。一併查證並寫進結論
- 有 Langfuse 測試專案的 key 就實打一次（只送本 repo 測試用的假題目）；沒有就寫「未實打」與理由，不向任何人要 key
- 修法只寫選項與代價（例：改走 OTel 屬性 `langfuse.experiment.*`、改用 SDK 新版的哪個方法），不實作，回報後由協調定

實際路徑：`eval/dev/eval/` 下兩個模組被項目呼叫的入口
寫入端：無（只查與加測試）
驗收分派：執行者自驗
手冊：不適用（函式庫，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 自己的分支併 main；閘門 無；等 無

## 驗收

1. 結論表：兩個模組各自用到的每個 API 或 SDK 方法一列，狀態附來源連結與日期。會紅：有一個呼叫點沒列，或狀態沒有來源
2. 測試釘住現況：對已移除的端點，用替身回 410 時模組的行為（報錯、靜默略過或寫成功）有一支測試斷言。會紅：模組行為改了而測試沒跟著改
3. 修法選項至少兩個，各寫要改的檔與對引用項目的影響。會紅：只有一個選項或沒寫影響
4. Python 3.11 與 3.14 的測試綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 「寫得進去」不等於「看得到」：舊 API 回 2xx 而新畫面讀不到時，模組會回報成功，不會有錯誤訊息。結論要分開寫這兩件
- 只查官方 SDK 的 docstring 會漏掉 Cloud 端已經移除、而 SDK 舊版還留著的方法；以 Cloud 的 changelog 與實際回應為準

## 不要做

- 不改兩個模組的實作與公開介面，不打 tag
- 不搬項目的程式進來（項目建議把 `EvalStamp`、`LangfuseApi` 移進 agent-kit，不在本單範圍）
- 發現非改不可才能查下去，停下來回報

## 進度
- 16:32 session-window：派出 backend-ak-langfuse-api
- 16:38 backend-ak-langfuse-api：查完、測試補完，結論如下。3.11 與 3.14 各 546 passed、4 skipped；`pre-commit run --all-files` 綠；lint-imports、mypy 綠
- 16:38 backend-ak-langfuse-api：暫定：`python-expert` skill 在本機找不到（Skill 工具與 skill 目錄都沒有），照 CLAUDE.md 規則與既有程式風格寫
- 16:38 backend-ak-langfuse-api：未實打：環境沒有 Langfuse key，單子規定不向人要。以下「Cloud 實際回應」以官方文件為準，沒有自己的回應紀錄
- 16:38 backend-ak-langfuse-api：風險低，不開 diff 審查子代理（只限中、高級）

### 結論表

SDK 版本會決定 `run_experiment` 打哪個端點，所以分兩欄：本 repo lockfile 鎖的 langfuse 5.3.0，與 `eval/pyproject.toml` 下限允許的 3.4.0～4.18.0（下載 wheel 讀原始碼）。

| 模組 | 呼叫點 | 實際端點 | 狀態 | 來源 |
|---|---|---|---|---|
| sync、experiment | `client.get_dataset(name)` | `GET /api/public/v2/datasets/{name}` | 仍可用 | 遷移 FAQ 指 v1 datasets 由 v2 取代，v2 不在移除清單：[deprecated-api-migration](https://langfuse.com/faq/all/deprecated-api-migration)（頁面無日期，2026-12-11 讀）；SDK 3.4.0～5.3.0 都打 v2 |
| sync、experiment | `get_dataset` 內翻頁取 items、`dataset.items` | `GET /api/public/dataset-items` | 仍可用 | 同上頁：沒有 dataset-items 的棄用；[compatibility](https://langfuse.com/docs/compatibility) 移除清單沒有它（2026-12-11 讀） |
| sync | `client.create_dataset(...)`（含寫 metadata） | `POST /api/public/v2/datasets` | 仍可用 | 同第一列 |
| sync | `client.create_dataset_item(id=...)` | `POST /api/public/dataset-items` | 仍可用 | 同第二列 |
| sync | `dataset.updated_at`、`dataset.metadata` | 上面 GET 的欄位 | 仍可用 | SDK 5.3.0 `DatasetClient` 仍有這兩個屬性 |
| experiment | `langfuse.api.NotFoundError` | 不打端點 | 仍可用 | SDK 5.3.0 仍匯出 |
| experiment | `dataset.run_experiment(...)`，SDK 5.x | OTel span 帶 `langfuse.experiment.*`，經 `/api/public/otel`；分數 `POST /api/public/scores`；`GET /api/public/projects` 取 project id | 仍可用，新畫面讀得到 | [Python v4→v5](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5)：v5 runner 改送 span 屬性、不再呼叫 `POST /api/public/dataset-run-items`；SDK 5.3.0 `_client/client.py` `_process_experiment_item` |
| experiment | `dataset.run_experiment(...)`，SDK 3.4～4.18 | 逐筆 `POST /api/public/dataset-run-items` | 已移除；回報的項目實測寫得進去但新畫面讀不到，文件寫的是移除，兩邊不一致，未實打無法裁定 | [deprecated-api-migration](https://langfuse.com/faq/all/deprecated-api-migration)：Cloud 於 2026-11-16 移除，含 `POST /dataset-run-items`；[experiment-runs-not-visible-v4](https://langfuse.com/faq/all/experiment-runs-not-visible-v4)：沒有 `langfuse.experiment.*` 屬性的 run 新畫面不顯示；SDK 4.18.0 該端點 docstring 寫明「will be removed on November 16, 2026」 |
| experiment | `result.dataset_run_id`、`result.dataset_run_url` | 不打端點 | SDK 5.x：可用但已是 `experiment_id`、`experiment_url` 的過時別名，發 DeprecationWarning，SDK 下個大版可能拿掉；SDK 4.x：dataset-run-items 失敗時兩者為 `None` | SDK 5.3.0 `experiment.py` `ExperimentResult`；4.18.0 `client.py` 的 `except Exception` 只記 log |
| （兩模組都沒用） | `GET /api/public/datasets/{name}/runs`、`get_dataset_run(s)`、`delete_dataset_run` | — | 已移除（回報的 410 在此） | [compatibility](https://langfuse.com/docs/compatibility)、v4→v5 升級頁 |

「寫得進去」與「看得到」分開寫：
- 寫得進去：SDK 4.x 下就算 Cloud 回錯（410 或其他），SDK 吞掉錯誤，模組照樣回 dict、記「建立完成」log，呼叫端看不出失敗。若 Cloud 真如回報收下寫入，回的 URL 指向舊的 `/datasets/{id}/runs/{run}` 頁
- 看得到：只有 SDK 5.x 寫的 experiment 會出現在新畫面

回報項目指出的 trace 問題，查證屬實：每個 experiment item 連到 SDK 在這次呼叫新建的 trace（根 span `experiment-item-run`，底下是 `experiment-item-task` 與 evaluator span），不是被評的 agent 那一筆。原因是 `task` 只拿 item id 查本地 report，report 裡沒有 agent 的 trace id；SDK 的 `run_experiment` 也沒有參數可以指定既有 trace。文件裡把既有 trace 掛進 experiment 只有一種做法：帶原 trace id、observation id 與精確起訖時間重送 span。取代要等 ClickHouse 合併，沒有時間保證。文件把它定位為補救舊資料，不是常規做法（[experiment-runs-not-visible-v4](https://langfuse.com/faq/all/experiment-runs-not-visible-v4)）。

### 測試釘住的現況

`eval/tests/test_eval_langfuse_cloud_api.py`，真的 SDK client 配 httpx 替身，已移除端點一律回 410：
- experiment 在 SDK 5.x 不打已移除端點，回傳的 URL 是 `/experiments/results?baseline=`
- span 帶 `langfuse.experiment.id`、`dataset.id`、`item.id`
- 每個 item 的 trace 根是 SDK 建的 `experiment-item-run`，沒有 agent span
- 模組讀的是過時別名，會發 DeprecationWarning
- SDK 4.x 回傳形狀（`dataset_run_id=None`）下，模組回 dict、不拋錯、不回 `None`
- sync 的 push、pull、check_drift 只打 v2 datasets 與 dataset-items

`eval/README.md` 加一段「Langfuse Cloud 2026-11-16 之後」。

### 修法選項（不實作，由協調定）

1. 下限升到 langfuse 5，改讀 `experiment_id`、`experiment_url`。改 `eval/pyproject.toml`（`langfuse>=5`）、`langfuse_experiment.py`（回傳鍵名可保留舊名，只換讀的屬性）、對應測試。影響：還在 langfuse 4.x 的引用項目要升 SDK；v4→v5 有破壞性變更（要 Python 3.11 以上、伺服器 v4.59.0 以上、拿掉 dataset run 查詢函式），項目自己有呼叫那些函式的要一起改。回傳鍵名不變的話，呼叫端程式不用動。trace 連不到 agent 的問題不解決
2. 不動下限，只讓失敗看得見：`dataset_run_id` 是 `None` 時記 warning 並回傳 `None`（跟「dataset 不存在」同一種略過語意）。改 `langfuse_experiment.py` 與測試。影響：引用項目在 4.x 下會從「假成功」變成「略過」，有檢查回傳值的呼叫端行為改變；新畫面仍看不到，只是不再誤報。可以跟選項 1 一起做，讓 1 之前的版本也不誤報
3. 讓 experiment item 就是 agent 的 trace：跑評估時（`harness.run_all` 逐案呼叫 adapter 那一刻）就在 agent 的 span 上帶 `langfuse.experiment.*` 屬性，不再事後連。改 `harness.py`、`ports.EvalAdapter`（adapter 要能接收 experiment 的 OTel context），`langfuse_experiment.py` 改成只送分數或整個拿掉。影響：公開介面改動，要走契約；每個引用項目的 adapter 要改；`dev.eval` 會開始碰 OTel 屬性名，要決定是否仍守「不依賴 Langfuse」（屬性只是字串，可以不 import langfuse）。代價最高，但是唯一讓 experiment 畫面點進去看到 agent 實際執行過程的做法
4. 不建議：改用 SDK `run_experiment` 讓 `task` 真的重跑 adapter。trace 會是真的，但每筆案例 LLM 多跑一次，結果也跟本地結果檔不是同一次執行，模組 docstring 已排除這條
- 16:39 session-window：結案 backend-ak-langfuse-api @ 8d8251f
