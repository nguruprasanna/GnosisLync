"""Site topology and catalogues. Organisation and topology changes are for platform administrators."""

from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from gnosis import topology
from gnosis.context.db import tenant_transaction
from gnosis_api.deps import Ctx, EngineDep, PlatformAdminCtx

router = APIRouter(prefix="/v1", tags=["topology"])

_ENVIRONMENTS = text("""
    SELECT env.environment_id, env.code, env.env_class, env.runtime, t.code AS tenant_code,
           t.name AS tenant_name, s.code AS site_code, i.code AS instance_code,
           p.code AS product_code, r.code AS release_code, r.ordinal AS release_ordinal
    FROM environment env
    JOIN tenant t ON t.tenant_id = env.tenant_id
    JOIN system_instance i ON i.instance_id = env.instance_id
    JOIN site s ON s.site_id = i.site_id
    JOIN product_release r ON r.release_id = env.release_id
    JOIN product p ON p.product_id = r.product_id
    WHERE env.valid_to IS NULL
    ORDER BY t.code, s.code, i.code, env.code
""")


@router.get("/environments")
def list_environments(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"environments": [dict(r) for r in conn.execute(_ENVIRONMENTS).mappings()]}


# ------------------------------------------------------------------------------------- organisations
@router.get("/topology")
def get_topology(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    """Visible organisations with their sites, system instances and environments."""
    with tenant_transaction(eng, ctx) as conn:
        return {"tenants": topology.tree(conn)}


@router.get("/catalog")
def get_catalog(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    """Knowledge kinds (with widget fields), domains, licences and products."""
    with tenant_transaction(eng, ctx) as conn:
        return topology.catalog(conn)


@router.post("/tenants", status_code=201)
def create_tenant(body: topology.NewTenant, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Create an organisation. You are granted it at once; refresh your token to act in it."""
    with tenant_transaction(eng, ctx) as conn:
        return {"tenant_id": topology.create_tenant(conn, ctx, body), "code": body.code}


@router.post("/sites", status_code=201)
def create_site(body: topology.NewSite, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"site_id": topology.create_site(conn, ctx, body)}


@router.post("/instances", status_code=201)
def create_instance(body: topology.NewInstance, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"instance_id": topology.create_instance(conn, ctx, body)}


@router.post("/environments", status_code=201)
def create_environment(
    body: topology.NewEnvironment, ctx: PlatformAdminCtx, eng: EngineDep
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"environment_id": topology.create_environment(conn, ctx, body)}
