# dev-eval

評估機制：載入案例、逐案呼叫項目的 adapter、比對預期與觀察、組裝報告。
不跑任何 graph，只認兩種純資料：案例（`dict`）與觀察值（`list[dict]`）。

## 注入什麼

| 接縫 | 呼叫端給 |
|---|---|
| `harness.run_all(cases_path, adapter, extra_events=None)`、`harness.run_cases(data, adapter, cases_file=)` | 實作 `ports.EvalAdapter` 的物件：把一筆案例跑過 agent，回傳觀察值；選填 `extra_events` 是項目自己的事件表，見下方事件段 |
| `recorded.load_recorded_cases(source, agent=)` | 有 `accepted_cases(agent=)` 的物件（`dev.record` 的 `RecordStore` 就是），見最後一段 |
| `langfuse_sync.push/pull/check_drift(..., client=)` | Langfuse client（選用安裝） |
| `langfuse_experiment.run_experiment_from_report(client=...)` | Langfuse client；`None` 代表不同步 |

Langfuse 相關模組是選用安裝 `dev-eval[langfuse]`。沒裝時 `import dev.eval` 與其他
模組照常可用，只有 import 那兩個模組會失敗並提示安裝方式。本套件不讀環境變數，
不自己建 Langfuse client。

### Langfuse Cloud 2026-11-16 之後

Cloud 在這天移除 v3 的 dataset run API（`/api/public/datasets/{name}/runs`、
`/api/public/dataset-run-items`），experiment 改由 OTel span 上的 `langfuse.experiment.*`
屬性合成。對兩個模組的影響：

- `langfuse_sync` 只用 v2 datasets 與 dataset-items，不受影響
- `run_experiment_from_report` 透過 SDK 的 `run_experiment()` 建 experiment。langfuse 5
  以上走 OTel，新的 experiment 畫面讀得到；4.x 以前寫 `dataset-run-items`，Cloud 上會
  失敗。所以 `dev-eval[langfuse]` 的下限是 `langfuse>=5`
- SDK 沒回傳 experiment id 時，函式記 warning 並回傳 `None`，與「dataset 不存在」同一種
  略過，不回傳 id 是 `None` 的 dict
- 已知限制：experiment item 連到的是 SDK 這次新建的 trace，不是當初被評的 agent 那一筆
  trace；SDK 的 `run_experiment()` 沒有參數可以指定既有 trace

`eval/tests/test_eval_langfuse_cloud_api.py` 釘住上面幾點。

### 從 langfuse 4.x 升上來

`dev-eval[langfuse]` 要求 `langfuse>=5`，還鎖在 4.x 的引用項目要一起升 SDK。
`run_experiment_from_report` 的參數與回傳鍵名（`run_name`、`dataset_run_id`、
`dataset_run_url`）不變，呼叫它的程式不用改；值改取自 SDK 5 的 `experiment_id`、
`experiment_url`。

SDK v4→v5 本身的破壞性變更，項目自己有用到的要一起處理：

- 要 Python 3.11 以上
- 自架伺服器要 v4.59.0 以上
- 拿掉 dataset run 的查詢函式（`get_dataset_run`、`get_dataset_runs`、`delete_dataset_run`）

來源：[Langfuse Python SDK v4 → v5 升級說明](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5)、
[SDK releases](https://github.com/langfuse/langfuse-python/releases)

## 最小用法

```python
import asyncio
from pathlib import Path

from dev.eval.harness import run_all, write_report


class Adapter:
    async def run_case(self, case: dict, *, verbose: bool = False) -> list[dict]:
        # 把 case["input"]["turns"] 逐輪餵進 agent，回傳每輪的 state 與事件
        return [{"turn_index": 0, "state": {}, "events": []}]


report = asyncio.run(run_all(Path("evals/cases.v1.json"), Adapter()))
write_report(report, Path("evals/results/latest.json"))
```

事件名稱要先登記，未登記的名稱會讓 `run_all` 失敗。登記處有兩個：

- 跨項目會比較、共用 comparator 要認的事件，加進 `dev.eval.events.KNOWN_EVENTS`
- 只有一個項目用的事件，呼叫 `run_all` 時用 `extra_events` 傳入，格式同共用表（名稱 → 一句說明）

```python
PROJECT_EVENTS = {
    "step_skipped": "表單流程這一輪使用者選擇略過某個選填步驟",
}

report = asyncio.run(
    run_all(Path("evals/cases.v1.json"), Adapter(), extra_events=PROJECT_EVENTS)
)
```

`extra_events` 在跑第一筆案例前先檢查：名稱與 `KNOWN_EVENTS` 重複（共用事件直接用，
不重登記）、名稱不是非空字串、說明空白，都會直接 raise。

### 指名案例驗哪個檢查點

案例的 `metadata.checkpoints` 寫設計檢查點的 id（例：`["hallucination"]`），`run_all`、`run_cases` 用 `commit=` 給這次跑的版本。兩個都原樣寫進報告（每筆結果的 `checkpoints`、報告最上層的 `commit`），`dev-graphdoc` 的 `graphdoc-evidence` 讀它們產出印證檔。沒給 `commit` 時印證一律算過期。

## 對話紀錄裡的已收案例

對話紀錄（`dev-record`）裡被人轉成評估案例、狀態為「已收」的，可以直接拿來跑：

```python
from dev.eval.harness import run_cases
from dev.eval.recorded import load_recorded_cases

data = await load_recorded_cases(store, agent="assistant")   # store 有 accepted_cases() 就行
report = await run_cases(data, Adapter(), cases_file="recorded")
```

`run_cases` 跟 `run_all` 一樣，只是吃已經讀進來的 `{"version", "items"}`，不讀檔。`load_recorded_cases` 不 import `dev-record`，`store` 只要有 `accepted_cases(agent=)`、回純 dict 就行。

轉出來的案例只有當初問的那一輪，`expected_output` 是確認人寫的、格式同手寫案例。確認人寫的正解原文、當初 agent 的回答、來源回答 id、trace id、確認人與他當下的角色放在 `metadata`，比對不用。
