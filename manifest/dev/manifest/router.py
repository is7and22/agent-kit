"""`GET /agent/{id}/manifest`：回目前版本；帶 `?version=` 回那一版。

    app.include_router(
        build_manifest_router(
            manifests={"assistant": manifest},
            verify_token=verify,
            archive=lambda r: r.app.state.record_store,
        ),
        prefix="/agui",
    )

路徑與 `dev.chat.agui.build_copilot_router` 同一個慣例（factory 不收 prefix）。

- `verify_token(request)`：與對話端點同一支，驗不過自己丟 `HTTPException(401)`
- `can_view(identity, agent_id)`：選用，回 `False` 時 403；不注入時已驗身分都可讀
- `archive(request)`：選用，取舊版用；不給時只有目前版本查得到

順序：驗身分（401）→ agent 存不存在（404）→ 看不看得到（403）→ 版本（404）。
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from dev.manifest.archive import ManifestArchive
from dev.manifest.model import Manifest

VerifyToken = Callable[[Request], dict[str, Any]]
CanView = Callable[[dict[str, Any], str], bool | Awaitable[bool]]


def build_manifest_router(
    *,
    manifests: Mapping[str, Manifest] | Callable[[Request], Mapping[str, Manifest]],
    verify_token: VerifyToken,
    archive: Callable[[Request], ManifestArchive] | None = None,
    can_view: CanView | None = None,
) -> APIRouter:
    """見模組 docstring。`manifests` 給 `{agent_id: Manifest}`，或從 request 取它的函式。"""
    if not callable(manifests):
        _check_keys(manifests)
    router = APIRouter()

    def current(request: Request) -> Mapping[str, Manifest]:
        if callable(manifests):
            found = manifests(request)
            _check_keys(found)
            return found
        return manifests

    async def get_manifest(request: Request, requested_agent_id: str, version: str | None = None) -> dict[str, Any]:
        identity = verify_token(request)
        manifest = current(request).get(requested_agent_id)
        if manifest is None:
            raise HTTPException(status_code=404, detail=f"Unknown agent: {requested_agent_id}")
        if can_view is not None:
            allowed = can_view(identity, requested_agent_id)
            if inspect.isawaitable(allowed):
                allowed = await allowed
            if not allowed:
                raise HTTPException(status_code=403, detail="not allowed to view this agent")
        if version is None or version == manifest.version:
            return manifest.to_json()
        if archive is not None:
            stored = await archive(request).get_manifest(requested_agent_id, version)
            if stored is not None:
                return stored
        raise HTTPException(status_code=404, detail=f"manifest version not found: {version}")

    router.add_api_route("/agent/{requested_agent_id}/manifest", get_manifest, methods=["GET"])
    return router


def _check_keys(manifests: Mapping[str, Manifest]) -> None:
    """存檔以 `manifest.id` 為鍵、端點以路徑的 agent id 查：兩者不同時舊版會一律 404，建立時就擋。"""
    wrong = {key: m.id for key, m in manifests.items() if key != m.id}
    if wrong:
        raise ValueError(f"manifests 的鍵必須等於 manifest.id：{wrong}")


__all__ = ["build_manifest_router"]
