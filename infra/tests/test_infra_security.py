"""`dev.infra.security.JwtVerifier` 的認證規則。"""

from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from dev.infra.security import JwtVerifier

SECRET = "test-secret-for-unit-tests-only-0000"

USER_TOKEN = {"typ": "access", "tid": "tenant-1", "uid": "user-1", "sub": "auth-1"}
PROXY_TOKEN = {"org_path": "root.tenant1", "sub": "task-1"}  # 租戶放在另一個 claim
EXCHANGE_TICKET = {"typ": "exchange", "sub": "auth-1"}


def _verifier(**kwargs: Any) -> JwtVerifier:
    defaults: dict[str, Any] = {
        "secret": SECRET,
        "tenant_claims": ("tid", "org_path"),
        "user_claims": ("uid", "sub"),
        "rejected_token_types": frozenset({"exchange"}),
    }
    defaults.update(kwargs)
    return JwtVerifier(**defaults)


def _sign(claims: dict[str, Any], *, with_exp: bool = True, secret: str = SECRET) -> str:
    payload = dict(claims)
    if with_exp:
        payload["exp"] = int(time.time()) + 3600
    return jwt.encode(payload, secret, algorithm="HS256")


def test_valid_token_decodes() -> None:
    assert _verifier().decode(_sign(USER_TOKEN))["tid"] == "tenant-1"


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(_sign(USER_TOKEN, with_exp=False), id="沒有exp"),
        pytest.param(jwt.encode({**USER_TOKEN, "exp": int(time.time()) - 1}, SECRET, algorithm="HS256"), id="已過期"),
        pytest.param(_sign(USER_TOKEN, secret="another-test-secret-for-unit-tests-00"), id="別的密鑰"),
        pytest.param("not-a-jwt", id="格式錯"),
    ],
)
def test_invalid_tokens_are_401(token: str) -> None:
    """沒有 exp 的 token 也要擋：PyJWT 只在 exp 存在時才驗它。"""
    with pytest.raises(HTTPException) as e:
        _verifier().decode(token)
    assert e.value.status_code == 401
    assert e.value.detail == "Invalid or expired token"  # 不把解碼錯誤原文回給呼叫端


def test_rejected_token_type_cannot_be_used_as_access_token() -> None:
    with pytest.raises(HTTPException) as e:
        _verifier().decode(_sign(EXCHANGE_TICKET))
    assert e.value.status_code == 401


def test_tenant_found_in_any_configured_claim() -> None:
    v = _verifier()
    assert v.resolve_tenant(v.decode(_sign(USER_TOKEN))).tenant_id == "tenant-1"
    assert v.resolve_tenant(v.decode(_sign(PROXY_TOKEN))).tenant_id == "root.tenant1"


def test_user_falls_back_through_user_claims() -> None:
    v = _verifier()
    assert v.resolve_tenant({"tid": "t", "uid": "u"}).user_id == "u"
    assert v.resolve_tenant({"tid": "t", "sub": "s"}).user_id == "s"


def test_token_without_tenant_is_401() -> None:
    """fail closed：缺租戶的 token 放行的話，tenant_id 會以 None 流進工具層。"""
    v = _verifier()
    with pytest.raises(HTTPException) as e:
        v.resolve_tenant(v.decode(_sign({"typ": "access", "sub": "auth-1"})))
    assert e.value.status_code == 401


@pytest.mark.parametrize("kwargs", [{"secret": ""}, {"tenant_claims": ()}])
def test_misconfiguration_fails_at_construction(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _verifier(**kwargs)


def _app(verifier: JwtVerifier) -> TestClient:
    app = FastAPI()

    @app.get("/whoami")
    def whoami(request: Request) -> dict[str, Any]:
        return verifier.verify_bearer(request)

    return TestClient(app)


def test_verify_bearer_returns_identity_with_raw_token() -> None:
    token = _sign(USER_TOKEN)
    resp = _app(_verifier()).get("/whoami", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json() == {"tenant_id": "tenant-1", "user_id": "user-1", "user_token": token}


@pytest.mark.parametrize("header", [None, "Basic abc", f"Bearer {_sign(EXCHANGE_TICKET)}"])
def test_verify_bearer_rejects(header: str | None) -> None:
    headers = {"Authorization": header} if header else {}
    assert _app(_verifier()).get("/whoami", headers=headers).status_code == 401
