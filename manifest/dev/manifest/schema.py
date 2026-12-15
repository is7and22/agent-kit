"""JSON Schema：由 `Manifest` 型別產生，存成隨套件發布的固定路徑 `dev/manifest/manifest.schema.json`。

型別是手寫的唯一來源，schema 檔是產物。改了型別要重新產生：

    uv run python -m dev.manifest.schema --write

`manifest/tests` 有一支測試在兩者不一致時紅。別的 repo 的前端直接拿這個檔產生 TypeScript 型別。
"""

from __future__ import annotations

import json
import sys
from importlib import resources
from pathlib import Path
from typing import Any

from dev.manifest.model import Manifest

SCHEMA_FILE = "manifest.schema.json"
SCHEMA_ID = "https://github.com/is7and22/agent-kit/manifest/manifest.schema.json"


def generate_schema() -> dict[str, Any]:
    """型別 → JSON Schema（draft 2020-12，欄位用線材格式的別名）。"""
    schema = Manifest.model_json_schema(by_alias=True, mode="validation")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": SCHEMA_ID, **schema}


def render_schema() -> str:
    return json.dumps(generate_schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def schema_path() -> Path:
    """套件裡那份 schema 檔的路徑。"""
    return Path(str(resources.files("dev.manifest").joinpath(SCHEMA_FILE)))


def load_schema() -> dict[str, Any]:
    """讀套件裡那份 schema 檔。"""
    data: dict[str, Any] = json.loads(schema_path().read_text(encoding="utf-8"))
    return data


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = schema_path()
    if args == ["--write"]:
        path.write_text(render_schema(), encoding="utf-8")
        print(f"寫入 {path}")
        return 0
    if args == ["--check"]:
        if path.read_text(encoding="utf-8") != render_schema():
            print(f"{path} 與 Manifest 型別不一致，跑 python -m dev.manifest.schema --write", file=sys.stderr)
            return 1
        return 0
    print("用法：python -m dev.manifest.schema --write | --check", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
