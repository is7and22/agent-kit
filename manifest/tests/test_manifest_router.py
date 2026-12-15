"""驗收 4：`GET /agent/{id}/manifest` 與依版本存檔。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from manifest_sample import LABELS, build_graph

from dev.manifest import InMemoryManifestArchive, Manifest, archive_manifest, build_manifest, build_manifest_router


def _verify(request: Request) -> dict[str, Any]:
    if request.headers.get("authorization") != "Bearer test-token":
        raise HTTPException(status_code=401, detail="unauthorized")
    return {"tenant_id": "tenant-1", "user_id": request.headers.get("x-user", "user-1")}


AUTH = {"authorization": "Bearer test-token"}


def _manifest(path: Path, label: str = "回覆") -> Manifest:
    path.write_text(LABELS.replace('label = "回覆"', f'label = "{label}"'), encoding="utf-8")
    return build_manifest(build_graph(), labels=path, id="demo", name="示範", examples=["問一題"])


async def _start(path: Path, archive: InMemoryManifestArchive, label: str = "回覆") -> Manifest:
    """模擬 agent 啟動：產生 manifest，還沒存過的版本存一份。"""
    manifest = _manifest(path, label)
    await archive_manifest(archive, manifest)
    return manifest


def _client(manifest: Manifest, archive: InMemoryManifestArchive | None, **kwargs: Any) -> TestClient:
    app = FastAPI()
    app.include_router(
        build_manifest_router(
            manifests={"demo": manifest},
            verify_token=_verify,
            archive=(lambda r: archive) if archive is not None else None,
            **kwargs,
        ),
        prefix="/agui",
    )
    return TestClient(app)


async def test_manifest_endpoint_versions_and_archive(tmp_path: Path) -> None:
    archive = InMemoryManifestArchive()
    labels = tmp_path / "node_labels.toml"

    old = await _start(labels, archive)
    assert len(archive) == 1
    await _start(labels, archive)  # 同版本重啟
    assert len(archive) == 1

    new = await _start(labels, archive, label="回覆使用者")  # 改圖（標籤）後重啟
    assert len(archive) == 2
    assert new.version != old.version

    client = _client(new, archive)
    assert client.get("/agui/agent/demo/manifest").status_code == 401

    current = client.get("/agui/agent/demo/manifest", headers=AUTH)
    assert current.status_code == 200
    assert current.json() == new.to_json()

    same = client.get(f"/agui/agent/demo/manifest?version={new.version}", headers=AUTH)
    assert same.json() == new.to_json()

    previous = client.get(f"/agui/agent/demo/manifest?version={old.version}", headers=AUTH)
    assert previous.status_code == 200
    assert previous.json() == old.to_json()

    assert client.get("/agui/agent/demo/manifest?version=ffffffffffffffff", headers=AUTH).status_code == 404
    assert client.get("/agui/agent/other/manifest", headers=AUTH).status_code == 404


async def test_old_version_without_archive_is_404(tmp_path: Path) -> None:
    archive = InMemoryManifestArchive()
    labels = tmp_path / "node_labels.toml"
    old = await _start(labels, archive)
    new = await _start(labels, archive, label="回覆使用者")
    client = _client(new, None)
    assert client.get(f"/agui/agent/demo/manifest?version={old.version}", headers=AUTH).status_code == 404


@pytest.mark.parametrize("is_async", [False, True])
def test_can_view_denies_with_403(tmp_path: Path, is_async: bool) -> None:
    manifest = _manifest(tmp_path / "node_labels.toml")
    seen: list[tuple[str, str]] = []

    def sync_can_view(identity: dict[str, Any], agent_id: str) -> bool:
        seen.append((identity["user_id"], agent_id))
        return bool(identity["user_id"] == "user-1")

    async def async_can_view(identity: dict[str, Any], agent_id: str) -> bool:
        return sync_can_view(identity, agent_id)

    client = _client(manifest, None, can_view=async_can_view if is_async else sync_can_view)
    assert client.get("/agui/agent/demo/manifest", headers=AUTH).status_code == 200
    assert client.get("/agui/agent/demo/manifest", headers={**AUTH, "x-user": "user-2"}).status_code == 403
    assert seen == [("user-1", "demo"), ("user-2", "demo")]
    # 沒身分仍先 401，不先問看不看得到
    assert client.get("/agui/agent/demo/manifest").status_code == 401
    assert len(seen) == 2


def test_without_can_view_any_verified_identity_reads(tmp_path: Path) -> None:
    client = _client(_manifest(tmp_path / "node_labels.toml"), None)
    assert client.get("/agui/agent/demo/manifest", headers={**AUTH, "x-user": "user-9"}).status_code == 200


def test_manifest_keys_must_match_ids(tmp_path: Path) -> None:
    """存檔以 manifest.id 為鍵：dict 鍵不同時舊版會一律 404，建立時就擋。"""
    manifest = _manifest(tmp_path / "node_labels.toml")
    with pytest.raises(ValueError, match="manifest.id"):
        build_manifest_router(manifests={"other": manifest}, verify_token=_verify)
