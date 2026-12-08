"""鎖檔：每支提示詞上一次被接受的指紋與評估狀態。

只有 `eval` 與 `accept` 兩個命令寫它；`check` 與 graphdoc 只讀。

```json
{
  "version": 1,
  "prompts": {
    "aide.system": {
      "sha": "0123456789abcdef",
      "status": "評估過",
      "run_tag": "aide.system_2026-12-08T083000Z_abc1234_p0123456789abcdef",
      "passed": 18, "total": 20,
      "updated_at": "2026-12-08T08:30:00Z",
      "approved_by": null
    }
  }
}
```
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

LOCK_VERSION = 1

STATUS_PASSED = "評估過"
STATUS_FAILED = "評估不過"
STATUS_UNEVALUATED = "未評估"
STATUSES = (STATUS_PASSED, STATUS_FAILED, STATUS_UNEVALUATED)


class LockFileError(ValueError):
    """鎖檔的形狀不對。手改壞了要看得出來，不當成空的。"""


@dataclass(frozen=True)
class LockEntry:
    sha: str
    status: str
    updated_at: str
    run_tag: str | None = None
    passed: int | None = None
    total: int | None = None
    approved_by: str | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise LockFileError(f"狀態 {self.status!r} 不是 {list(STATUSES)} 之一")


def parse_lock(text: str | None) -> dict[str, LockEntry]:
    """鎖檔文字 → {名稱: LockEntry}。`None`（沒有鎖檔）回空的。"""
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LockFileError(f"鎖檔不是合法 JSON：{exc}") from exc
    if not isinstance(data, Mapping) or not isinstance(data.get("prompts"), Mapping):
        raise LockFileError("鎖檔要有 prompts 對照表")
    entries: dict[str, LockEntry] = {}
    for name, raw in data["prompts"].items():
        if not isinstance(raw, Mapping):
            raise LockFileError(f"鎖檔的 {name} 不是對照表")
        try:
            entries[name] = LockEntry(**raw)
        except TypeError as exc:
            raise LockFileError(f"鎖檔的 {name} 欄位不對：{exc}") from exc
    return entries


def dump_lock(entries: Mapping[str, LockEntry]) -> str:
    """鍵排序、固定縮排、結尾換行：同樣的內容永遠產生同樣的文字，diff 才乾淨。"""
    body: dict[str, Any] = {
        "version": LOCK_VERSION,
        "prompts": {name: asdict(entries[name]) for name in sorted(entries)},
    }
    return json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
