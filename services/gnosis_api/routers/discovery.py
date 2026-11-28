"""Database discovery sources and runs (see gnosis.discovery.sql)."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter

from gnosis.context.db import tenant_transaction
from gnosis.discovery import sql as service
from gnosis_api.deps import Ctx, EngineDep, ObjectsDep, PlatformAdminCtx, SecretsDep

router = APIRouter(prefix="/v1/sources", tags=["discovery"])


@router.get("")
def list_sources(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"sources": service.list_sources(conn)}


@router.post("", status_code=201)
def register(
    body: service.NewSource, ctx: PlatformAdminCtx, eng: EngineDep, secrets: SecretsDep
) -> dict[str, Any]:
    """Register a PostgreSQL database for discovery. Use a read-only database user; the connection string
    is stored encrypted and never returned."""
    with tenant_transaction(eng, ctx) as conn:
        return {"source_id": service.register_source(conn, ctx, secrets, body)}


@router.post("/{source_id}:run")
def run(
    source_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep, secrets: SecretsDep, store: ObjectsDep
) -> dict[str, Any]:
    """Discover the source's tables and columns now; proposals land in the Inbox."""
    with tenant_transaction(eng, ctx) as conn:
        return service.run_discovery(conn, ctx, secrets, store, source_id)


@router.post("/{source_id}:suspend")
def suspend(source_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        service.set_source_status(conn, ctx, source_id, "SUSPENDED")
    return {"source_id": source_id, "status": "SUSPENDED"}


@router.post("/{source_id}:resume")
def resume(source_id: UUID, ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        service.set_source_status(conn, ctx, source_id, "APPROVED")
    return {"source_id": source_id, "status": "APPROVED"}


@router.get("/{source_id}/runs")
def runs(source_id: UUID, ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"runs": service.list_runs(conn, source_id)}
