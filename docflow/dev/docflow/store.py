"""儲存層 port：項目全文、附件、遮蔽後的項目、各層產出、檢查結果、審稿紀錄、冪等鍵。

state 只放 id、hash 與短的值；節點要全文時自己從這裡讀。

介面是同步的：節點在事件迴圈裡直接呼叫。實作若要走網路（例如遠端資料庫），每次呼叫要短，
或在實作內部自己排程；慢的實作會擋住同一個 worker 上平行的摘要。`InMemoryDocStore` 是記憶體實作，
開發、測試與實測腳本用；正式環境由項目照 `DocStore` 實作一份注入。

讀遮蔽後的項目時找不到就 raise，不退回原文：遮蔽失敗而靜默送出原文不會有任何錯誤訊息，
這裡是最後一道。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from dev.docflow.model import (
    Attachment,
    CheckResult,
    Collection,
    Example,
    Group,
    Item,
    Output,
    Result,
    Review,
)

#: 冪等鍵：(collection hash, step, step_version)
StepKey = tuple[str, str, str]


class NotRedactedError(LookupError):
    """要讀的項目沒有遮蔽後的版本。不退回原文。"""


@runtime_checkable
class DocStore(Protocol):
    def put_collection(self, collection: Collection) -> None: ...
    def collection(self, collection_id: str) -> Collection: ...
    def items(self, collection_id: str) -> list[Item]: ...
    def attachments(self, collection_id: str) -> list[Attachment]: ...

    def put_redacted(self, collection_id: str, items: Sequence[Item]) -> None: ...
    def redacted(self, collection_id: str, item_ids: Iterable[str] | None = None) -> list[Item]: ...

    def put_groups(self, collection_id: str, groups: Sequence[Group]) -> None: ...
    def group(self, collection_id: str, group_id: str) -> Group: ...

    def put_examples(self, collection_id: str, examples: Sequence[Example]) -> None: ...
    def examples(self, collection_id: str) -> list[Example]: ...

    def put_output(self, output: Output) -> None: ...
    def output(self, output_id: str) -> Output: ...

    def put_checks(self, collection_id: str, round: int, stage: str, results: Sequence[CheckResult]) -> None: ...
    def checks(self, collection_id: str, round: int) -> list[CheckResult]: ...

    def put_review(self, collection_id: str, review: Review) -> None: ...
    def reviews(self, collection_id: str) -> list[Review]: ...

    def put_result(self, result: Result) -> None: ...
    def result(self, collection_id: str) -> Result | None: ...

    def step(self, key: StepKey) -> str | None: ...
    def put_step(self, key: StepKey, output_id: str) -> None: ...

    def put_case(self, case: Mapping[str, Any]) -> None: ...
    def case(self, case_id: str) -> Mapping[str, Any]: ...
    def put_report(self, run_tag: str, report: Mapping[str, Any]) -> None: ...
    def report(self, run_tag: str) -> Mapping[str, Any]: ...


class InMemoryDocStore:
    """記憶體實作。同一個集合重跑時，產出與審稿紀錄先清掉再寫（`put_collection` 時）。"""

    def __init__(self) -> None:
        self._collections: dict[str, Collection] = {}
        self._redacted: dict[str, dict[str, Item]] = {}
        self._groups: dict[str, dict[str, Group]] = {}
        self._examples: dict[str, list[Example]] = {}
        self._outputs: dict[str, Output] = {}
        self._checks: dict[tuple[str, int], dict[str, list[CheckResult]]] = {}
        self._reviews: dict[str, list[Review]] = {}
        self._results: dict[str, Result] = {}
        self._steps: dict[StepKey, str] = {}
        self._cases: dict[str, Mapping[str, Any]] = {}
        self._reports: dict[str, Mapping[str, Any]] = {}

    def put_collection(self, collection: Collection) -> None:
        cid = collection.id
        self._collections[cid] = collection
        self._redacted.pop(cid, None)
        self._groups.pop(cid, None)
        self._examples.pop(cid, None)
        self._reviews.pop(cid, None)
        self._results.pop(cid, None)
        for key in [k for k in self._checks if k[0] == cid]:
            del self._checks[key]

    def collection(self, collection_id: str) -> Collection:
        return self._collections[collection_id]

    def items(self, collection_id: str) -> list[Item]:
        return sorted(self._collections[collection_id].items, key=lambda i: (i.seq, i.id))

    def attachments(self, collection_id: str) -> list[Attachment]:
        return list(self._collections[collection_id].attachments)

    def put_redacted(self, collection_id: str, items: Sequence[Item]) -> None:
        self._redacted[collection_id] = {i.id: i for i in items}

    def redacted(self, collection_id: str, item_ids: Iterable[str] | None = None) -> list[Item]:
        done = self._redacted.get(collection_id)
        if done is None:
            raise NotRedactedError(f"集合 {collection_id} 沒有遮蔽後的項目")
        if item_ids is None:
            return sorted(done.values(), key=lambda i: (i.seq, i.id))
        missing = [i for i in item_ids if i not in done]
        if missing:
            raise NotRedactedError(f"集合 {collection_id} 的 {missing[:5]} 沒有遮蔽後的版本")
        return sorted((done[i] for i in item_ids), key=lambda i: (i.seq, i.id))

    def put_groups(self, collection_id: str, groups: Sequence[Group]) -> None:
        self._groups[collection_id] = {g.id: g for g in groups}

    def group(self, collection_id: str, group_id: str) -> Group:
        return self._groups[collection_id][group_id]

    def put_examples(self, collection_id: str, examples: Sequence[Example]) -> None:
        self._examples[collection_id] = list(examples)

    def examples(self, collection_id: str) -> list[Example]:
        return list(self._examples.get(collection_id, []))

    def put_output(self, output: Output) -> None:
        self._outputs[output.id] = output

    def output(self, output_id: str) -> Output:
        return self._outputs[output_id]

    def put_checks(self, collection_id: str, round: int, stage: str, results: Sequence[CheckResult]) -> None:
        self._checks.setdefault((collection_id, round), {})[stage] = list(results)

    def checks(self, collection_id: str, round: int) -> list[CheckResult]:
        stages = self._checks.get((collection_id, round), {})
        return [r for stage in sorted(stages) for r in stages[stage]]

    def put_review(self, collection_id: str, review: Review) -> None:
        self._reviews.setdefault(collection_id, []).append(review)

    def reviews(self, collection_id: str) -> list[Review]:
        return list(self._reviews.get(collection_id, []))

    def put_result(self, result: Result) -> None:
        self._results[result.collection_id] = result

    def result(self, collection_id: str) -> Result | None:
        return self._results.get(collection_id)

    def step(self, key: StepKey) -> str | None:
        return self._steps.get(key)

    def put_step(self, key: StepKey, output_id: str) -> None:
        self._steps[key] = output_id

    def put_case(self, case: Mapping[str, Any]) -> None:
        self._cases[str(case["id"])] = case

    def case(self, case_id: str) -> Mapping[str, Any]:
        return self._cases[case_id]

    def put_report(self, run_tag: str, report: Mapping[str, Any]) -> None:
        self._reports[run_tag] = report

    def report(self, run_tag: str) -> Mapping[str, Any]:
        return self._reports[run_tag]
