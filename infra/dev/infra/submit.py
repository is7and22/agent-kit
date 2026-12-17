"""`dev.contracts.submit.TaskSubmitter` 的兩個轉接。

- `InProcessSubmitter`：行程內同步執行，開發與測試用。`submit()` 回來時工作已經做完
- `CelerySubmitter`：交給 Celery（選用安裝 `dev-infra[celery]`）。`Celery` app 由呼叫端
  給，或由 `dev.infra.autoconfig` 照環境變數造

消費端只認 `TaskSubmitter`，換轉接不必改程式。
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from celery import Celery


class InProcessSubmitter:
    """行程內同步執行：`handlers` 是「工作名稱 → 函式」，`submit()` 直接呼叫 `handler(**params)`。

    工作丟的例外原樣往外丟：開發時要看得到。`queue` 只記下來不分流（`submitted` 看得到）。
    只收同步函式：`submit()` 是同步介面，在事件迴圈裡跑不了 coroutine。
    """

    def __init__(self, handlers: Mapping[str, Callable[..., Any]]) -> None:
        for name, fn in handlers.items():
            if inspect.iscoroutinefunction(fn):
                raise TypeError(f"InProcessSubmitter 只收同步函式，{name!r} 是 async")
        self._handlers = dict(handlers)
        #: 交出過的工作：(id, 名稱, 參數, 佇列類別)
        self.submitted: list[tuple[str, str, dict[str, Any], str | None]] = []

    def submit(self, name: str, params: Mapping[str, Any] | None = None, *, queue: str | None = None) -> str:
        try:
            handler = self._handlers[name]
        except KeyError:
            raise KeyError(f"沒有這個工作：{name!r}（已註冊：{sorted(self._handlers)}）") from None
        task_id = uuid.uuid4().hex
        kwargs = dict(params or {})
        self.submitted.append((task_id, name, kwargs, queue))
        handler(**kwargs)
        return task_id


class CelerySubmitter:
    """交給 Celery。

    `queues` 把佇列類別對到 Celery 的實際佇列名；類別不在表裡就直接當佇列名，`queue=None`
    交給 Celery 的路由設定決定。

    工作在這個行程有註冊（`app.tasks` 裡有）就用 `apply_async`，`task_always_eager` 才會生效；
    沒註冊（執行端在別的服務）用 `send_task` 只送名稱。
    """

    def __init__(self, app: Celery, *, queues: Mapping[str, str] | None = None) -> None:
        self._app = app
        self._queues = dict(queues or {})

    def submit(self, name: str, params: Mapping[str, Any] | None = None, *, queue: str | None = None) -> str:
        options: dict[str, Any] = {}
        if queue is not None:
            options["queue"] = self._queues.get(queue, queue)
        kwargs = dict(params or {})
        task = self._app.tasks.get(name)
        if task is not None:
            result = task.apply_async(kwargs=kwargs, **options)
        else:
            result = self._app.send_task(name, kwargs=kwargs, **options)
        return str(result.id)
