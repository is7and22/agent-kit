"""讓測試可以 `import trace_support`（pytest 用 importlib 模式，不會自動把本目錄加進 sys.path）。"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from typing import Any  # noqa: E402 - 要先把本目錄加進 sys.path

import pytest  # noqa: E402
from trace_support import load_rows  # noqa: E402


@pytest.fixture
def subgraph_rows() -> list[dict[str, Any]]:
    return load_rows("subgraph")


@pytest.fixture
def denied_rows() -> list[dict[str, Any]]:
    return load_rows("denied")
