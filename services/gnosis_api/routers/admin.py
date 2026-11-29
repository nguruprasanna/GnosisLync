"""Platform administration: user accounts, role profiles, service-account API tokens and licences."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from gnosis import audit, licences
from gnosis.accounts import NewUser, UserUpdate, create_user, get_user, list_users, update_user
from gnosis.accounts.users import login_record
from gnosis.context.db import tenant_transaction
from gnosis_api.deps import EngineDep, PlatformAdminCtx, RolesDep
from gnosis_api.problems import ApiProblem
from gnosis_api.routers.auth import issue

router = APIRouter(prefix="/v1/admin", tags=["admin"])


class TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ttl_days: int = Field(default=90, ge=1, le=730)


class LicenceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cross_client_reuse: bool


class LicenceOverride(BaseModel):
    """A client's own licence terms; omitted fields inherit the global licence."""

    model_config = ConfigDict(extra="forbid")
    cross_client_reuse: bool | None = None
    disclosure_policy: (
        Literal["VERBATIM_ALLOWED", "SHORT_QUOTE_WITH_ATTRIBUTION", "SYNTHESIS_ONLY", "INTERNAL_ONLY"] | None
    ) = None
    external_llm_allowed: bool | None = None


@router.get("/roles")
def list_roles(roles: RolesDep, ctx: PlatformAdminCtx) -> dict[str, Any]:
    out = []
    for rid in sorted(roles.ids()):
        p = roles.get(rid)
        assert p is not None  # noqa: S101 - listed ids exist
        auth = p.authority()
        out.append(
            {
                "id": rid,
                "display_name": p.display_name,
                "review_domains": sorted(auth.domains) if auth else [],
                "max_significance": auth.max_significance.name if auth else None,
                "entity_kinds": sorted(auth.entity_kinds) if auth else [],
                "package_scopes": sorted(p.package_authority.scopes),
            }
        )
    return {"roles": out}


@router.get("/users")
def users(ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"users": list_users(conn)}


@router.post("/users", status_code=201)
def add_user(body: NewUser, ctx: PlatformAdminCtx, eng: EngineDep, roles: RolesDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        user_id = create_user(conn, body, roles.ids())
        _audit(conn, ctx, "user.created", user_id, {"username": body.username, "roles": body.roles})
        found = get_user(conn, user_id)
    assert found is not None  # noqa: S101 - just created
    return found


@router.patch("/users/{user_id}")
def change_user(
    user_id: UUID, body: UserUpdate, ctx: PlatformAdminCtx, eng: EngineDep, roles: RolesDep
) -> dict[str, Any]:
    if ctx.principal.user_id == user_id and (body.active is False or body.is_admin is False):
        raise ApiProblem(
            409, "SELF_LOCKOUT", "You cannot deactivate yourself or remove your own admin rights"
        )
    with tenant_transaction(eng, ctx) as conn:
        update_user(conn, user_id, body, roles.ids())
        _audit(
            conn, ctx, "user.updated", user_id,
            {k: v for k, v in body.model_dump(exclude_none=True).items() if k != "password"},
        )  # fmt: skip
        found = get_user(conn, user_id)
    assert found is not None  # noqa: S101 - update_user raises NOT_FOUND
    return found


@router.post("/users/{user_id}/tokens", status_code=201)
def api_token(
    user_id: UUID, body: TokenRequest, ctx: PlatformAdminCtx, eng: EngineDep, request: Request
) -> dict[str, Any]:
    """Issue a long-lived API token for an account (typically a service account). Revoke it by setting
    ``revoke_tokens`` or deactivating the account."""
    with tenant_transaction(eng, ctx) as conn:
        user = get_user(conn, user_id)
        if user is None:
            raise ApiProblem(404, "NOT_FOUND", "User not found")
        _audit(conn, ctx, "user.token_issued", user_id, {"ttl_days": body.ttl_days})
    with eng.connect() as conn:
        record = login_record(conn, user["username"])
    if record is None:
        raise ApiProblem(409, "USER_INACTIVE", "Account is not active")
    return {"token": issue(request, record, body.ttl_days * 86400), "expires_in_days": body.ttl_days}


def _audit(conn: Any, ctx: Any, action: str, user_id: UUID, details: dict[str, Any]) -> None:
    audit.record(conn, ctx, action, tenant_id=None, object_ref=f"user:{user_id}", details=details)


@router.patch("/licences/{licence_id}")
def change_licence(
    licence_id: UUID, body: LicenceUpdate, ctx: PlatformAdminCtx, eng: EngineDep
) -> dict[str, Any]:
    """Allow or forbid cross-client reuse under a licence for every client without an override. Audited."""
    with tenant_transaction(eng, ctx) as conn:
        return licences.update_global(conn, ctx, licence_id, body.cross_client_reuse)


@router.get("/licences/{licence_id}/tenants")
def licence_overrides(licence_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"overrides": licences.list_overrides(conn, licence_id)}


@router.put("/licences/{licence_id}/tenants/{tenant_id}")
def set_licence_override(
    licence_id: UUID, tenant_id: UUID, body: LicenceOverride, ctx: PlatformAdminCtx, eng: EngineDep
) -> dict[str, Any]:
    """Give one client its own terms for a licence (they take precedence for that client). Audited."""
    with tenant_transaction(eng, ctx) as conn:
        return licences.set_override(conn, ctx, licence_id, tenant_id, body.model_dump())


@router.delete("/licences/{licence_id}/tenants/{tenant_id}")
def clear_licence_override(
    licence_id: UUID, tenant_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep
) -> dict[str, Any]:
    """Remove a client's override; the global licence applies again. Audited."""
    with tenant_transaction(eng, ctx) as conn:
        return licences.clear_override(conn, ctx, licence_id, tenant_id)
