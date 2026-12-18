"""讓假資料模組（`docflow_fixtures`）可以用模組名 import。"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
