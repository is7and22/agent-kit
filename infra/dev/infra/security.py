"""JWT（HS256）驗證，以及 AG-UI 端點要的 `verify_token`。

密鑰與 claim 名稱都由呼叫端給，本模組不讀環境變數。各簽發端放租戶與使用者的
claim 不同，所以 claim 名稱是參數，預設值只是常見寫法。

    verifier = JwtVerifier(secret=settings.jwt_secret, tenant_claims=("tid",))
    router = build_copilot_router(..., verify_token=verifier.verify_bearer)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import HTTPException, Request
from loguru import logger

ALGORITHM = "HS256"


@dataclass(frozen=True)
class TenantContext:
    """從 claims 正規化出來的身分。"""

    tenant_id: str
    user_id: str | None


@dataclass(frozen=True)
class JwtVerifier:
    """驗 HS256 JWT，並從 claims 取出租戶與使用者。

    - `secret`：簽章密鑰，空字串在建構時就丟 `ValueError`（通常代表設定沒給，
      讓它在啟動時失敗，比每個請求都 401 好追）。
    - `tenant_claims`：依序找第一個有值的 claim 當租戶。不同簽發端可能把租戶放在
      不同 claim，任一個有就算有。
    - `user_claims`：同上，使用者。
    - `rejected_token_types`：`token_type_claim` 的值落在這裡就拒絕。用途是擋
      「只能拿來換 token、不能當存取 token 用」的票。
    - `required_claims`：PyJWT 只在 claim **存在**時才驗它，沒有 `exp` 的 token 會直接
      通過；預設要求 `exp`，擋掉永不過期的 token。

    不驗 `iss`、`aud`：要不要驗取決於簽發端有沒有寫，由呼叫端在 `decode` 之後自己判。
    """

    secret: str
    tenant_claims: Sequence[str] = ("tenant_id",)
    user_claims: Sequence[str] = ("sub",)
    token_type_claim: str = "typ"
    rejected_token_types: frozenset[str] = field(default_factory=frozenset)
    required_claims: Sequence[str] = ("exp",)

    def __post_init__(self) -> None:
        if not self.secret:
            raise ValueError("JwtVerifier.secret 不可為空")
        if not self.tenant_claims:
            raise ValueError("JwtVerifier.tenant_claims 至少要一個 claim 名稱")

    def decode(self, token: str) -> dict[str, Any]:
        """驗簽、驗必要 claim（預設 `exp`），並擋 `rejected_token_types`。失敗丟 401。"""
        try:
            payload: dict[str, Any] = jwt.decode(
                token,
                self.secret,
                algorithms=[ALGORITHM],
                options={"require": list(self.required_claims)},
            )
        except jwt.PyJWTError as e:
            # 錯誤原文只進 log：它會告訴對方 token 是過期、簽章錯還是缺欄位
            logger.warning("[Security] decode error: {}", e)
            raise HTTPException(status_code=401, detail="Invalid or expired token") from e

        if payload.get(self.token_type_claim) in self.rejected_token_types:
            logger.warning("[Security] rejected token type: {}", payload.get(self.token_type_claim))
            raise HTTPException(status_code=401, detail="Token type cannot be used as an access token")
        return payload

    def resolve_tenant(self, payload: dict[str, Any]) -> TenantContext:
        """從 claims 取出租戶，缺值直接 401（fail closed）。

        放行缺租戶的 token，`tenant_id` 會以 `None` 流進工具層，產出無法歸戶的資料。
        """
        tenant = _first_present(payload, self.tenant_claims)
        if not tenant:
            logger.warning("[Security] token lacks tenant identity | sub={}", payload.get("sub"))
            raise HTTPException(status_code=401, detail="Token lacks tenant identity")
        user = _first_present(payload, self.user_claims)
        return TenantContext(tenant_id=str(tenant), user_id=str(user) if user else None)

    def verify_bearer(self, request: Request) -> dict[str, Any]:
        """`build_copilot_router(verify_token=...)` 用的驗證：讀 `Authorization: Bearer`。

        回 `{"tenant_id", "user_id", "user_token"}`。`user_token` 是原樣的 token，
        讓工具層拿呼叫者自己的憑證打下游服務，由下游再驗一次。
        """
        header = request.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        token = header[len("Bearer ") :]

        payload = self.decode(token)
        ctx = self.resolve_tenant(payload)
        return {
            "tenant_id": ctx.tenant_id,
            "user_id": ctx.user_id,
            "user_token": token,
        }


def _first_present(payload: dict[str, Any], claims: Sequence[str]) -> object:
    for claim in claims:
        value = payload.get(claim)
        if value:
            return value
    return None
