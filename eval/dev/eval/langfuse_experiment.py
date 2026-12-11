"""把 `harness.run_all()` 已經跑出來的結果連回 Langfuse Dataset，讓 Experiments
表格能 side-by-side 比較不同次重跑。不重新執行任何 case。

選用安裝：需要 `dev-eval[langfuse]`。Langfuse client 由呼叫端注入；傳 `None` 代表
Langfuse 未啟用，直接跳過。這裡不讀環境變數、不自己建 client。

## `task` 不重新執行 case，只查表

SDK 的 `run_experiment()` 設計成對每個 dataset item 跑一次任務，但 `report` 已經是
跑完的結果。`task` 只拿 `item.id` 去 `report["results"]` 查同一個 id 的結果原樣
回傳：不必為了接 Experiments 讓每筆 case 的 LLM 呼叫多跑一次，也確保 Langfuse 上
的分數與本地結果檔是同一次執行。

## 只送粗粒度分數

comparator 的結果是多重結構化斷言，這裡只送 `case_passed`（0/1）與 divergence
數量當 comment。Experiments 是側邊比較用的總覽，結構化的真相仍在本地結果檔。

## dataset 要先 push

這裡不會自動 push。找不到 dataset、或沒有任何 item 對得上本地結果時，記 log 並
回傳 `None`，不擋呼叫端：Langfuse 是選用的可觀測性層，評估本身不該因此跑不動。

SDK 沒回傳 experiment id 時同樣記 warning 並回傳 `None`，不回傳 id 是 `None` 的 dict，
免得呼叫端把失敗當成功。

## 需要 langfuse 5 以上

SDK 5 的 `ExperimentResult` 欄位是 `experiment_id`、`experiment_url`；舊名
`dataset_run_id`、`dataset_run_url` 是會發 DeprecationWarning 的別名。回傳 dict 的
鍵名維持舊名。
"""
from __future__ import annotations

from typing import Any

from loguru import logger

try:
    from langfuse import Evaluation, Langfuse
    from langfuse.api import NotFoundError
except ImportError as e:  # 選用相依：只有這個模組需要 langfuse
    raise ImportError(
        "dev.eval.langfuse_experiment 需要 langfuse，請安裝 dev-eval[langfuse]"
    ) from e


def run_experiment_from_report(
    *,
    client: Langfuse | None,
    dataset_name: str,
    report: dict,
    run_name: str,
    description: str | None = None,
) -> dict | None:
    """把 `report["results"]`（`run_all()` 的輸出）連回 `dataset_name` 對應的
    Langfuse dataset，回傳 `run_name`、`dataset_run_id`、`dataset_run_url`（值取自 SDK 的
    `experiment_id`、`experiment_url`）。

    `client`：呼叫端建好的 Langfuse client；`None` 代表未啟用，直接回傳 `None`。
    dataset 不存在、一筆 item 都對不上本地結果、或 SDK 沒回傳 experiment id 時也回傳
    `None`（記 warning，不擋呼叫端）。
    """
    if client is None:
        logger.debug("[eval] 沒有注入 Langfuse client，跳過 Experiments 連線")
        return None

    try:
        dataset = client.get_dataset(dataset_name)
    except NotFoundError:
        logger.warning(
            f"[eval] Langfuse dataset {dataset_name!r} 不存在，Experiments 連線跳過。"
            f"先用 dev.eval.langfuse_sync.push 把案例集 push 上去"
        )
        return None

    results_by_id = {r["id"]: r for r in report["results"]}
    matched = sum(1 for item in dataset.items if item.id in results_by_id)
    if matched == 0:
        logger.warning(
            f"[eval] dataset {dataset_name!r} 裡沒有任何 item id 對得上本地結果，"
            f"案例集可能沒 push 過或版本對不上，Experiments 連線跳過"
        )
        return None
    if matched < len(dataset.items):
        logger.warning(
            f"[eval] dataset {dataset_name!r} 有 {len(dataset.items) - matched} 筆 item "
            f"在本地結果裡找不到對應 case，那些 item 這次不會有分數"
        )

    # SDK 以關鍵字呼叫 task 與 evaluator，並可能多傳參數，所以用 **_kwargs 吸收
    def task(*, item: Any, **_kwargs: Any) -> Any:
        return results_by_id.get(item.id)

    def case_passed_evaluator(*, output: Any, **_kwargs: Any) -> Evaluation:
        if output is None:
            return Evaluation(name="case_passed", value=0, comment="本地結果找不到這個 case id")
        n = len(output.get("divergences") or [])
        comment = (
            "pass" if output["passed"]
            else f"{n} 處 divergence，first_divergence_turn={output.get('first_divergence_turn')}"
        )
        return Evaluation(name="case_passed", value=1 if output["passed"] else 0, comment=comment)

    result = dataset.run_experiment(
        name=dataset_name,
        run_name=run_name,
        description=description,
        task=task,
        evaluators=[case_passed_evaluator],
    )
    if result.experiment_id is None:
        logger.warning(
            f"[eval] Langfuse 沒有回傳 experiment id，dataset {dataset_name!r} 的 Experiments "
            f"連線沒有建立（SDK 已記錄失敗原因），這次不會有 Experiments 紀錄"
        )
        return None
    logger.info(f"[eval] Langfuse Experiments run 建立完成 | {result.experiment_url}")
    # 鍵名沿用 SDK 4.x 的 dataset_run_*，呼叫端不必改
    return {
        "run_name": result.run_name,
        "dataset_run_id": result.experiment_id,
        "dataset_run_url": result.experiment_url,
    }
