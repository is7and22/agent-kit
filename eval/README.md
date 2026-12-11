# dev-eval

評估機制：載入案例、逐案呼叫項目的 adapter、比對預期與觀察、組裝報告。
不跑任何 graph，只認兩種純資料：案例（`dict`）與觀察值（`list[dict]`）。

## 注入什麼

| 接縫 | 呼叫端給 |
|---|---|
| `harness.run_all(cases_path, adapter, extra_events=None)` | 實作 `ports.EvalAdapter` 的物件：把一筆案例跑過 agent，回傳觀察值；選填 `extra_events` 是項目自己的事件表，見下方事件段 |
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
  以上走 OTel，新的 experiment 畫面讀得到；4.x 以前寫 `dataset-run-items`，失敗時 SDK
  只記 log，本函式仍回傳 dict（`dataset_run_id` 是 `None`），看起來像成功。要在
  Cloud 上用，裝 langfuse 5 以上
- experiment item 連到的是 SDK 這次新建的 trace，不是當初被評的 agent 那一筆 trace

`eval/tests/test_eval_langfuse_cloud_api.py` 釘住上面幾點。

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
