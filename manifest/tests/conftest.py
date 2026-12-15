"""讓假 agent（`manifest_sample`）可以用模組名 import，並提供標籤檔 fixture。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from manifest_sample import LABELS  # noqa: E402 — 要先把本目錄放進 sys.path


@pytest.fixture
def labels_path(tmp_path: Path) -> Path:
    path = tmp_path / "node_labels.toml"
    path.write_text(LABELS, encoding="utf-8")
    return path
