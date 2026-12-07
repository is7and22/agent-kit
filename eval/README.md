# dev-eval

評估機制：載入案例、逐案呼叫項目的 adapter、比對預期與觀察、組裝報告。
不跑任何 graph，只認兩種純資料：案例（`dict`）與觀察值（`list[dict]`）。

## 注入什麼

| 接縫 | 呼叫端給 |
|---|---|
| `harness.run_all(cases_path, adapter)` | 實作 `ports.EvalAdapter` 的物件：把一筆案例跑過 agent，回傳觀察值 |
| `langfuse_sync.push/pull/check_drift(..., client=)` | Langfuse client（選用安裝） |
| `langfuse_experiment.run_experiment_from_report(client=...)` | Langfuse client；`None` 代表不同步 |

Langfuse 相關模組是選用安裝 `dev-eval[langfuse]`。沒裝時 `import dev.eval` 與其他
模組照常可用，只有 import 那兩個模組會失敗並提示安裝方式。本套件不讀環境變數，
不自己建 Langfuse client。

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

事件名稱要先登記在 `dev.eval.events.KNOWN_EVENTS`，未登記的名稱會讓 `run_all` 失敗。
