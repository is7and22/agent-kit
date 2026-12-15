"""依版本存檔：每個版本存一份，只增不改，同版本不重存。

存在哪裡由呼叫端注入。`dev.record.postgres.PostgresRecordStore` 形狀對得上（`manifest_versions` 表），
沒有資料庫的 agent 用 `InMemoryManifestArchive`（行程結束就沒了，只適合測試與開發）。

    await archive_manifest(app.state.record_store, manifest)   # 啟動時呼叫一次
"""

from __future__ import annotations

from typing import Any, Protocol

from dev.manifest.model import Manifest


class ManifestArchive(Protocol):
    async def save_manifest(self, agent: str, version: str, manifest: dict[str, Any]) -> bool:
        """存一份；這個 agent 的這個版本已經存過就不動，回 `False`。新存的回 `True`。"""
        ...

    async def get_manifest(self, agent: str, version: str) -> dict[str, Any] | None:
        """取某一版；沒有回 `None`。"""
        ...


async def archive_manifest(archive: ManifestArchive, manifest: Manifest) -> bool:
    """agent 啟動或第一次產生 manifest 時呼叫：這個版本還沒存過就存一份。回是否新存。"""
    return await archive.save_manifest(manifest.id, manifest.version, manifest.to_json())


class InMemoryManifestArchive:
    """行程內的存檔。只增不改的規則同資料庫版。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}

    async def save_manifest(self, agent: str, version: str, manifest: dict[str, Any]) -> bool:
        key = (agent, version)
        if key in self._rows:
            return False
        self._rows[key] = dict(manifest)
        return True

    async def get_manifest(self, agent: str, version: str) -> dict[str, Any] | None:
        row = self._rows.get((agent, version))
        return dict(row) if row is not None else None

    def __len__(self) -> int:
        return len(self._rows)


__all__ = ["InMemoryManifestArchive", "ManifestArchive", "archive_manifest"]
