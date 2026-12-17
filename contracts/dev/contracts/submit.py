"""派背景工作的 port：消費端只認這個介面，不 import 佇列套件。

轉接在 `dev.infra.submit`：`CelerySubmitter`（選用安裝 `dev-infra[celery]`）與
`InProcessSubmitter`（行程內同步執行，開發與測試用），由組裝根注入。

    def schedule_digest(submitter: TaskSubmitter, thread_id: str) -> str:
        return submitter.submit("digest.build", {"thread_id": thread_id}, queue="batch")
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TaskSubmitter(Protocol):
    """把一件工作交給背景執行。

    - `name`：工作名稱，跟執行端註冊的名字一致
    - `params`：關鍵字參數；要能被序列化（JSON 可表示的值），跨行程才送得過去
    - `queue`：可選的佇列類別（例 `"batch"`）；轉接決定它對到哪條實際佇列，不給用預設

    回傳這件工作的 id，給呼叫端記錄或查詢用。只保證「交出去了」，不等工作做完。
    """

    def submit(self, name: str, params: Mapping[str, Any] | None = None, *, queue: str | None = None) -> str: ...
