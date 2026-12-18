"""一個集合是一個背景工作：經 TaskSubmitter 派出，執行端跑內層圖。"""
from __future__ import annotations

import asyncio

from docflow_fixtures import FakeModel, make_config, meeting_collection
from langgraph.checkpoint.memory import InMemorySaver

from dev.docflow import TASK_NAME, InMemoryDocStore, Verdict, build_inner_graph, collection_task, submit_collection
from dev.infra.submit import InProcessSubmitter


def test_submit_runs_one_collection() -> None:
    store = InMemoryDocStore()
    graph = build_inner_graph(make_config({"m1": meeting_collection("m1")}, FakeModel()), store,
                              checkpointer=InMemorySaver())
    submitter = InProcessSubmitter({TASK_NAME: collection_task(graph)})

    task_id = submit_collection(submitter, "m1")

    assert task_id
    [(_, name, params, queue)] = submitter.submitted
    assert (name, params, queue) == (TASK_NAME, {"source": "m1", "thread_id": "docflow:m1"}, "batch")
    result = asyncio.run(store.result("m1"))
    assert result is not None and result.verdict is Verdict.PASS
