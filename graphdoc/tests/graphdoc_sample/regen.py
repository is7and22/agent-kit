"""重產 golden：`PYTHONPATH=graphdoc/tests uv run python -m graphdoc_sample.regen`。

不直接跑 `graphdoc`：golden 裡 kit 子套件的雜湊是固定的假值，改 kit 才不用跟著重產。
"""
from __future__ import annotations

from pathlib import Path

from dev.graphdoc import cli, inputs

GOLDEN = Path(__file__).resolve().parents[1] / "golden"


def fake_kit_digest(part: str) -> str:
    return "0" * 16


def main() -> None:
    inputs.kit_digest = fake_kit_digest
    for name in ("PROJECT", "LABELED"):
        cli.run(["--project", f"graphdoc_sample.project:{name}", "--out", str(GOLDEN)])


if __name__ == "__main__":
    main()
