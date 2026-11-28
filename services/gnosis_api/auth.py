"""Token verification → Principal.

Phase 0 supports HS256 tokens for development and tests only. Phase 1 adds OIDC (JWKS) verification
against the Svarm IdP behind the same ``TokenVerifier`` protocol.

Expected claims::

    sub      principal id
    aud/iss  must match settings
    exp      required
    tenants  {"<TENANT_CODE>": "<tenant uuid>", ...}   entitlements
    gnosis_shared_write  bool (optional)
    roles    ["<role profile id>", ...] (optional) role profiles the principal may act under
    principal_type  "HUMAN" | "SERVICE" (optional, default SERVICE). Review decisions require HUMAN.
    gnosis_admin  bool (optional) platform administrator (accounts, organisations, sources)
    name     display name (optional)
    uid, tv  local account id and token version (optional); checked per request so tokens can be revoked

Local accounts (``/v1/auth/login``) are signed with the same HS256 secret by :func:`mint_token`.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Protocol
from uuid import UUID

import jwt

from gnosis.context import ContextError, Principal, PrincipalKind


class TokenVerifier(Protocol):
    def verify(self, token: str) -> tuple[Principal, dict[str, UUID]]: ...


class HS256DevVerifier:
    def __init__(self, secret: str, audience: str, issuer: str) -> None:
        if len(secret) < 32:
            raise ValueError("HS256 secret must be at least 32 characters")
        self._secret = secret
        self._audience = audience
        self._issuer = issuer

    def verify(self, token: str) -> tuple[Principal, dict[str, UUID]]:
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise ContextError("INVALID_TOKEN", str(exc)) from exc
        raw = claims.get("tenants") or {}
        if not isinstance(raw, dict):
            raise ContextError("INVALID_TOKEN", "tenants claim must be an object")
        try:
            tenants = {str(code): UUID(str(tid)) for code, tid in raw.items()}
        except ValueError as exc:
            raise ContextError("INVALID_TOKEN", "tenants claim contains an invalid id") from exc
        roles = claims.get("roles") or []
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
            raise ContextError("INVALID_TOKEN", "roles claim must be a list of strings")
        try:
            kind = PrincipalKind(claims.get("principal_type", PrincipalKind.SERVICE.value))
        except ValueError as exc:
            raise ContextError("INVALID_TOKEN", "principal_type must be HUMAN or SERVICE") from exc
        user_id: UUID | None = None
        version: int | None = None
        if "uid" in claims:
            try:
                user_id, version = UUID(str(claims["uid"])), int(claims["tv"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ContextError("INVALID_TOKEN", "uid/tv claims are invalid") from exc
        principal = Principal(
            subject=str(claims["sub"]),
            tenant_ids=frozenset(tenants.values()),
            can_write_shared=claims.get("gnosis_shared_write") is True,
            roles=frozenset(roles),
            kind=kind,
            is_admin=claims.get("gnosis_admin") is True,
            display_name=str(claims["name"]) if claims.get("name") else None,
            user_id=user_id,
            token_version=version,
        )
        return principal, tenants

    def mint(self, claims: dict[str, Any], ttl_seconds: int) -> str:
        now = int(time.time())
        body = {
            **claims,
            "aud": self._audience,
            "iss": self._issuer,
            "iat": now,
            "exp": now + ttl_seconds,
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(body, self._secret, algorithm="HS256")


def account_claims(
    *,
    user_id: UUID,
    username: str,
    display_name: str,
    tenants: dict[str, UUID],
    roles: tuple[str, ...] | list[str],
    human: bool,
    is_admin: bool,
    shared_write: bool,
    token_version: int,
) -> dict[str, Any]:
    """Claims for a local account token (see the module docstring)."""
    return {
        "sub": f"user:{username}" if human else f"svc:{username}",
        "name": display_name,
        "uid": str(user_id),
        "tv": token_version,
        "tenants": {code: str(tid) for code, tid in tenants.items()},
        "roles": list(roles),
        "principal_type": "HUMAN" if human else "SERVICE",
        "gnosis_shared_write": shared_write or is_admin,
        "gnosis_admin": is_admin,
    }
