"""一個集合是一個背景工作：經 `dev.contracts.submit.TaskSubmitter` 派出，執行端跑內層圖。

    # 組裝根：派工端
    submit_collection(submitter, source="batch-17")

    # 組裝根：執行端（Celery worker 或 InProcessSubmitter）
    graph = build_inner_graph(config, store, checkpointer=checkpointer)
    handlers = {TASK_NAME: collection_task(graph)}

`source` 是短字串：它是背景工作的參數，也會進 state。thread_id 預設是
`docflow:<source>`，同一個集合重派會接著同一個 thread。
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph

from dev.contracts.submit import TaskSubmitter
from dev.docflow.graph import DocflowState

TASK_NAME = "docflow.run_collection"


def thread_id_for(source: str) -> str:
    return f"docflow:{source}"


def submit_collection(submitter: TaskSubmitter, source: str, *, queue: str | None = "batch",
                      thread_id: str | None = None) -> str:
    """派一個集合。回傳工作 id；只保證交出去了，不等跑完。"""
    return submitter.submit(TASK_NAME, {"source": source, "thread_id": thread_id or thread_id_for(source)},
                            queue=queue)


def collection_task(graph: CompiledStateGraph) -> Callable[..., dict[str, Any]]:
    """執行端的同步函式：跑完內層圖，回最後的 state。

    內部用 `asyncio.run`，所以要在沒有事件迴圈的執行緒裡呼叫（Celery worker 就是）。
    已經在 async 程式裡的，直接 `await graph.ainvoke(...)`，不要經這個函式。
    """
    def run(source: str, thread_id: str | None = None) -> dict[str, Any]:
        config: RunnableConfig = {"configurable": {"thread_id": thread_id or thread_id_for(source)}}
        state: DocflowState = {"source": source}
        return dict(asyncio.run(graph.ainvoke(state, config)))
    run.__name__ = "run_collection"
    return run
