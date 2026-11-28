"""Sign-in for local accounts, the current user's profile, token refresh and password change."""

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from gnosis.accounts import AccountError, LoginRecord, change_password, lookup_login, record_login
from gnosis.accounts.users import login_record
from gnosis_api.auth import HS256DevVerifier, account_claims
from gnosis_api.deps import EngineDep, PrincipalDep, RolesDep, SettingsDep
from gnosis_api.problems import ApiProblem

router = APIRouter(prefix="/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=10, max_length=200)


def _minter(request: Request) -> HS256DevVerifier:
    minter: HS256DevVerifier | None = request.app.state.minter
    if minter is None:
        raise ApiProblem(503, "LOGIN_NOT_CONFIGURED", "Sign-in is not configured (GNOSIS_JWT_HS256_SECRET)")
    return minter


def issue(request: Request, record: LoginRecord, ttl_seconds: int) -> str:
    return _minter(request).mint(
        account_claims(
            user_id=record.user_id,
            username=record.username,
            display_name=record.display_name,
            tenants=record.tenants,
            roles=record.roles,
            human=record.human,
            is_admin=record.is_admin,
            shared_write=record.shared_write,
            token_version=record.token_version,
        ),
        ttl_seconds,
    )


def _profile(record: LoginRecord, roles: RolesDep) -> dict[str, Any]:
    role_info = []
    for rid in record.roles:
        p = roles.get(rid)
        if p is None:
            continue
        auth = p.authority()
        role_info.append(
            {
                "id": rid,
                "display_name": p.display_name,
                "can_review": auth is not None,
                "review_domains": sorted(auth.domains) if auth else [],
                "max_significance": auth.max_significance.name if auth else None,
                "package_scopes": sorted(p.package_authority.scopes),
            }
        )
    return {
        "user_id": record.user_id,
        "username": record.username,
        "display_name": record.display_name,
        "is_admin": record.is_admin,
        "shared_write": record.shared_write or record.is_admin,
        "human": record.human,
        "roles": role_info,
        "tenants": [{"code": c, "tenant_id": t} for c, t in sorted(record.tenants.items())],
    }


@router.post("/login")
def login(
    body: LoginRequest, request: Request, eng: EngineDep, roles: RolesDep, settings: SettingsDep
) -> dict[str, Any]:
    _minter(request)
    with eng.begin() as conn:
        record = lookup_login(conn, body.username.strip().lower(), body.password)
        if record is None:
            raise ApiProblem(401, "INVALID_CREDENTIALS", "Wrong username or password")
        if not record.human:
            raise ApiProblem(
                403, "INTERACTIVE_LOGIN_FORBIDDEN", "Service accounts use API tokens, not sign-in"
            )
        record_login(conn, record.user_id)
    return {"token": issue(request, record, settings.token_ttl_hours * 3600), "user": _profile(record, roles)}


@router.get("/me")
def me(
    principal: PrincipalDep, eng: EngineDep, roles: RolesDep, request: Request, settings: SettingsDep
) -> dict[str, Any]:
    p, tenants = principal
    username = p.subject.split(":", 1)[-1]
    record = None
    if p.user_id is not None:
        with eng.connect() as conn:
            record = login_record(conn, username)
    if record is None:  # dev/test tokens without an account
        record = LoginRecord(
            user_id=p.principal_id,
            username=username,
            display_name=p.display_name or p.subject,
            is_admin=p.is_admin,
            shared_write=p.can_write_shared,
            human=p.kind.value == "HUMAN",
            roles=tuple(sorted(p.roles)),
            token_version=0,
            tenants=tenants,
        )
    out = _profile(record, roles)
    out["ai_enabled"] = request.app.state.assistant is not None
    out["ai_model"] = settings.llm_model if request.app.state.assistant is not None else None
    out["token_tenants_stale"] = set(record.tenants) != set(tenants)
    return out


@router.post("/refresh")
def refresh(
    principal: PrincipalDep, eng: EngineDep, roles: RolesDep, request: Request, settings: SettingsDep
) -> dict[str, Any]:
    """New token reflecting current account state (e.g. after an organisation was granted)."""
    p, _ = principal
    if p.user_id is None:
        raise ApiProblem(400, "NOT_A_LOCAL_ACCOUNT", "Only local accounts can refresh tokens")
    with eng.connect() as conn:
        record = login_record(conn, p.subject.split(":", 1)[-1])
    if record is None:
        raise ApiProblem(401, "INVALID_TOKEN", "Account is not active")
    return {"token": issue(request, record, settings.token_ttl_hours * 3600), "user": _profile(record, roles)}


@router.post("/password", status_code=204)
def password(body: PasswordChange, principal: PrincipalDep, eng: EngineDep) -> None:
    p, _ = principal
    if p.user_id is None:
        raise ApiProblem(400, "NOT_A_LOCAL_ACCOUNT", "Only local accounts have passwords")
    with eng.begin() as conn:
        try:
            change_password(conn, p.subject.split(":", 1)[-1], body.current_password, body.new_password)
        except AccountError as exc:
            raise ApiProblem(400, exc.code, "Password not changed", str(exc).split(": ", 1)[-1]) from exc
