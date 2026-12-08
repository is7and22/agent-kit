"""讓範例 agent（`graphdoc_sample`）可以用模組名 import：設定檔用模組名登記 prompt 與 slot。"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
