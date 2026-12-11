---
type: ticket
status: closed
session: backend-ak-langfuse-v5
repo: agent-kit
maps_to: [賦能]
dispatched_at: 2026-12-11T16:41:07
closed_at: 2026-12-11T16:44:25
closed_sha: 2d3fa6f
---
# eval 的 langfuse_experiment：SDK 下限升到 5、改讀新欄位，沒拿到結果就警告不再回報成功

主題歸：mini-16（協調 session 名稱，回報與提問用 SendMessage 傳給它）
角色：backend
範圍：`eval/pyproject.toml` 的 langfuse 選配依賴、`eval/dev/eval/` 的 `langfuse_experiment` 模組與它的測試、lockfile、`eval/README.md`；其他子套件不動
契約：不用改，公開函式的簽名與回傳鍵名不變，只改依賴下限與失敗時的回傳
對應：賦能（使用者看不到：開發用的評估工具）
風險：低（只動 dev 群組的評估工具，不碰任何 agent 執行路徑）
舊版 app 相容：不適用，函式庫。還在 langfuse 4.x 的引用項目要升 SDK，寫進 README 的升級說明

## 一句話

上一張單（`docs/tasks/2026-12-11-eval-langfuse-api-check.md`，結案 @ 8d8251f）查出：`langfuse_experiment` 在 SDK 5.x 可用但讀的是過時別名 `dataset_run_id`、`dataset_run_url`；下限 `>=3.4.0` 允許的 3.4～4.18 會靜默假成功。這張單做上一張的修法選項 1 加 2。

authorized: 「要」（2026-12-11 16:40，使用者對 mini-16，回「要開單修 agent-kit 的這兩件嗎？」：SDK 版本下限升到 5、改讀新的欄位名稱；沒拿到結果就明確印出警告，不再回報成功）

## 資訊與規則

- 下限升到 `langfuse>=5`，讀 `experiment_id`、`experiment_url`；回傳的 dict 鍵名保留舊名，呼叫端不用改
- 沒拿到 experiment id（`None`）時記 warning 並回傳 `None`，與「dataset 不存在」同一種略過語意；不得回傳一個 id 是 `None` 的 dict
- v4→v5 的破壞性變更（Python 3.11 以上、伺服器 v4.59.0 以上、拿掉 dataset run 查詢函式）寫進 README 的升級說明，附 Langfuse 的來源連結
- experiment item 連到 SDK 自建的 trace、不是 agent 那一筆（上一張的選項 3）不在本單；README 的已知限制寫一句

實際路徑：引用項目呼叫 `langfuse_experiment` 的入口函式
寫入端：無（不新增實體；只改依賴與回傳）
驗收分派：執行者自驗
手冊：不適用（函式庫，沒有使用者畫面）
資源：手機 無；頻道 無；併主幹 自己的分支併 main；閘門 無；等 無

## 驗收

1. `eval/pyproject.toml` 下限是 5，lockfile 重產；模組讀 `experiment_id`、`experiment_url`。會紅：仍讀 `dataset_run_id` 或 `dataset_run_url`（測試用只帶新屬性的替身結果）
2. 替身結果的 experiment id 是 `None` 時：回傳 `None`，且有 warning 紀錄（測試用 `caplog` 斷言訊息）。會紅：回傳 dict 或沒有 warning
3. 上一張單釘現況的那支「靜默假成功」測試改成斷言新行為，不刪。會紅：那支測試被刪掉或仍斷言假成功
4. Python 3.11 與 3.14 的測試綠、`pre-commit run --all-files` 綠

## 最容易漏的地方

- 上一張單的新測試建 Langfuse client 時傳了自己的 TracerProvider；新增的測試也要傳，不傳會改到 OTel 全域 provider，infra 的 traceparent 測試會紅，而紅的地方跟本單看起來無關
- 只改讀取屬性而沒改下限，4.x 照樣裝得進來；兩件要一起改

## 不要做

- 不改 `harness`、`EvalAdapter` 等公開介面，不做上一張的選項 3
- 不打 tag，tag 由協調決定
- 發現非改公開介面不可，停下來回報

## 進度
- 16:41 session-window：派出 backend-ak-langfuse-v5
- 16:43 backend-ak-langfuse-v5：完成。`eval/pyproject.toml` 改 `langfuse>=5`、lockfile 重產（只動 specifier，鎖的仍是 5.3.0）；模組改讀 `experiment_id`、`experiment_url`，回傳鍵名不變；沒有 experiment id 時記 warning 回傳 `None`。單元測試替身只帶新屬性；新增 None 情境測試（`eval/tests/conftest.py` 把 loguru 接到 caplog）；上一張釘現況的兩支測試改斷言新行為（`test_experiment_reads_current_result_fields`、`test_missing_experiment_id_is_reported_as_skip_not_success`），沒刪。換回舊模組跑，4 支紅。README 加 v4→v5 升級說明與已知限制。3.11 與 3.14 各 547 passed、4 skipped；lint-imports、mypy、`pre-commit run --all-files` 綠
  - 暫定：v4→v5 破壞性變更的內容沿用上一張單 2026-12-11 讀官方升級頁的結論，本單沒有重讀
  - diff 審查：風險低，不開子代理；技術 skill `python-expert` 在這台的 skill 清單裡找不到，照 repo 既有寫法
- 16:44 session-window：結案 backend-ak-langfuse-v5 @ 2d3fa6f
