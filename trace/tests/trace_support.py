"""dev-trace 測試共用的替身與常數（conftest 把本目錄加進 sys.path）。

夾具是從 OpenObserve 匯出的真 trace，去掉 prompt 原文、主機、org、服務名稱等可辨識內容，
只留本工具讀的欄位：

- `subgraph.json`：一次提問，走子圖（`ask` 流程裡再包一層 react 子圖），一次模型呼叫（經模型閘道）、
  一次工具呼叫，graph 之外有 HTTP 入口的 span
- `denied.json`：一次提問，權限檢查打後端拿到 401（ERROR span），graph 之前的 MCP 連線是另一段，不在
  invoke_agent 子樹裡

golden 改了要重產：`DEV_TRACE_UPDATE_GOLDEN=1 uv run pytest trace/tests`，再看 diff。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GOLDEN = HERE / "golden"
LABELS = FIXTURES / "node_labels.toml"

#: 假的設定：網址只用 .invalid 網域
ENV = {
    "OPENOBSERVE_URL": "http://openobserve.invalid",
    "OPENOBSERVE_ORG": "demo-org",
    "OPENOBSERVE_AUTH": "Basic ZmFrZTpmYWtl",
}
LANGFUSE = ["--langfuse-host", "https://langfuse.invalid", "--langfuse-project", "demo-project"]


def load_rows(name: str) -> list[dict[str, Any]]:
    rows = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    assert isinstance(rows, list)
    return rows


class FakeApi:
    """OpenObserve search API 的替身：依 SQL 裡的 trace id 回該 trace 的列（照分頁切），
    `invoke_agent` 的查詢回 `latest_rows`。記下每次呼叫給測試斷言。"""

    def __init__(self, traces: dict[str, list[dict[str, Any]]] | None = None,
                 latest_rows: list[dict[str, Any]] | None = None) -> None:
        self.traces = traces or {}
        self.latest_rows = latest_rows or []
        self.calls: list[dict[str, Any]] = []

    def search(self, sql: str, *, start_us: int, end_us: int, offset: int, size: int) -> list[dict[str, Any]]:
        self.calls.append({"sql": sql, "start_us": start_us, "end_us": end_us, "offset": offset, "size": size})
        if "invoke_agent" in sql:
            return self.latest_rows[offset:offset + size]
        match = re.search(r"trace_id = '([0-9a-f]+)'", sql)
        rows = self.traces.get(match.group(1), []) if match else []
        return rows[offset:offset + size]

