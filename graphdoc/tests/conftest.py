"""讓範例 agent（`graphdoc_sample`）可以用模組名 import：設定檔用模組名登記 prompt 與 slot。

golden 裡 kit 子套件的雜湊固定成假值：照實算的話，改 kit 任何一個子套件都要重產 golden。
真的雜湊由 `test_graphdoc_inputs.py` 驗。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


@pytest.fixture(autouse=True)
def fixed_kit_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    from graphdoc_sample.regen import fake_kit_digest

    monkeypatch.setattr("dev.graphdoc.inputs.kit_digest", fake_kit_digest)
