"""寫入端到讀取端：`NodeObserver` 經 sink 寫的欄位，照 OpenObserve 攤平成列後，`dev-trace` 摘要讀得回來。

假 tracer 依 run 開關 span，結束時照 OpenObserve 的樣子出一列（屬性名 `.` 換 `_`、時間奈秒與微秒）。
節點 span 叫 `execute_task <節點>`、根叫 `invoke_agent LangGraph`，同 LangChain instrumentation。
"""

from __future__ import annotations

from datetime import UTC
from typing import Any, TypedDict
from uuid import UUID

import pytest
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.graph import END, START, StateGraph

from dev.chat.span_fields import NodeObserver
from dev.trace import parse_span, render_text, summarize


class _Clock:
    def __init__(self) -> None:
        self.now = 2_000_000.0

    def __call__(self) -> float:
        return self.now


class _RowTracer(BaseCallbackHandler):
    run_inline = True

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.open: dict[UUID, dict[str, Any]] = {}
        self.rows: list[dict[str, Any]] = []

    def sink(self, run_id: UUID, attributes: Any) -> None:
        row = self.open[run_id]  # 已結束的 run 不在 open 裡：順序錯就 KeyError
        for key, value in attributes.items():
            row[key.replace(".", "_")] = value

    def on_chain_start(
        self,
        serialized: Any,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        name: str | None = None,
        **kw: Any,
    ) -> None:
        node = (metadata or {}).get("langgraph_node")
        row: dict[str, Any] = {
            "trace_id": "0" * 31 + "2",
            "span_id": run_id.hex[-16:],
            "start_time": int(self.clock() * 1e9),
            "service_name": "fake-agent",
            "span_kind": "1",
            "span_status": "UNSET",
        }
        if parent_run_id is None:
            row.update(operation_name="invoke_agent LangGraph", gen_ai_operation_name="invoke_agent",
                       gen_ai_agent_name="LangGraph")
        elif node and node == name:
            row.update(operation_name=f"execute_task {node}", gen_ai_operation_name="task", gen_ai_task_name=node)
        else:
            return
        if parent_run_id is not None:
            row["reference_parent_span_id"] = parent_run_id.hex[-16:]
        self.open[run_id] = row

    def _close(self, run_id: UUID, *, error: bool) -> None:
        row = self.open.pop(run_id, None)
        if row is None:
            return
        row["end_time"] = int(self.clock() * 1e9)
        row["duration"] = (row["end_time"] - row["start_time"]) // 1000
        if error:
            row["span_status"] = "ERROR"
        self.rows.append(row)

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id, error=False)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._close(run_id, error=True)


class _S(TypedDict):
    n: int


def test_fields_written_by_observer_are_read_back_by_dev_trace() -> None:
    clock = _Clock()
    tracer = _RowTracer(clock)

    def ask(state: _S) -> dict[str, Any]:
        clock.now += 0.25
        return {"n": 1}

    def fail(state: _S) -> dict[str, Any]:
        clock.now += 0.5
        raise LookupError("fake failure")

    g = StateGraph(_S)
    g.add_node("ask", ask)
    g.add_node("fail", fail)
    g.add_edge(START, "ask")
    g.add_edge("ask", "fail")
    g.add_edge("fail", END)
    observer = NodeObserver(tracer.sink, correlation_id="fake-call-9", enqueued_at=clock.now - 1.5, clock=clock)
    with pytest.raises(LookupError):
        g.compile().invoke({"n": 0}, config={"callbacks": [observer, tracer]})

    summary = summarize([parse_span(r) for r in tracer.rows])
    nodes = {n["id"]: n for n in summary["nodes"]}
    assert nodes["ask"]["outcome"] == "success"
    assert nodes["ask"]["queue_ms"] == 1500
    assert nodes["fail"]["outcome"] == "error"
    assert nodes["fail"]["error_type"] == "LookupError"
    assert "queue_ms" not in nodes["fail"]
    assert summary["correlation_id"] == "fake-call-9"

    text = render_text(summary, tz=UTC)
    assert "關聯編號  fake-call-9" in text
    assert "ask  排隊 1500.0 ms / 執行 250.0 ms  success" in text
    assert "fail  排隊 — / 執行 500.0 ms  error LookupError" in text
    assert "fake failure" not in text
