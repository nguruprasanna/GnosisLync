"""Temenos Transact knowledge: browse a client's Transact dictionary live, capture applications, explain and
share fields, decode records, starter knowledge (see gnosis.discovery.t24 and gnosis.capture.transact)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from gnosis.capture import transact
from gnosis.context.db import tenant_transaction
from gnosis.discovery import sql as discovery
from gnosis.discovery import t24
from gnosis_api.deps import Ctx, EngineDep, ObjectsDep, PlatformAdminCtx, SecretsDep
from gnosis_api.problems import ApiProblem

router = APIRouter(tags=["transact"])

Application = Annotated[str, Path(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._]+$")]


class CaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    applications: list[str] = Field(min_length=1, max_length=t24.MAX_APPLICATIONS)


class ShareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_ids: list[UUID] = Field(min_length=1, max_length=500)


class DecodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # the record as pasted (JSON or XML text); size-checked by the decoder
    record: str = Field(max_length=t24.MAX_RECORD_CHARS)
    source_id: UUID | None = None
    # an application name as in F_STANDARD_SELECTION (e.g. AA.ARRANGEMENT)
    application: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._]+$")


@router.get("/v1/transact/sources/{source_id}/applications")
def applications(
    *,
    source_id: UUID,
    ctx: PlatformAdminCtx,
    eng: EngineDep,
    secrets: SecretsDep,
    q: Annotated[str, Query(max_length=100)] = "",
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> dict[str, Any]:
    """Search the source's STANDARD.SELECTION for applications (live, read-only, nothing stored)."""
    with tenant_transaction(eng, ctx) as conn:
        access = t24.source_access(conn, secrets, source_id)
    return {"applications": t24.search_applications(access, q, limit)}


@router.get("/v1/transact/sources/{source_id}/applications/{application}")
def application(
    source_id: UUID, application: Application, ctx: PlatformAdminCtx, eng: EngineDep, secrets: SecretsDep
) -> dict[str, Any]:
    """One application's fields with JSON paths, view columns and SS/view mismatches (live, not stored)."""
    with tenant_transaction(eng, ctx) as conn:
        access = t24.source_access(conn, secrets, source_id)
    return t24.describe_application(access, application)


@router.post("/v1/transact/sources/{source_id}:capture")
def capture(
    *,
    source_id: UUID,
    body: CaptureRequest,
    ctx: PlatformAdminCtx,
    eng: EngineDep,
    secrets: SecretsDep,
    store: ObjectsDep,
) -> dict[str, Any]:
    """Discover the chosen applications now; proposals land in the Inbox."""
    with tenant_transaction(eng, ctx) as conn:
        t24.source_access(conn, secrets, source_id)
        return discovery.run_discovery(conn, ctx, secrets, store, source_id, applications=body.applications)


@router.get("/v1/transact/fields")
def explain(
    ctx: Ctx, eng: EngineDep, key: Annotated[str, Query(min_length=5, max_length=500)]
) -> dict[str, Any]:
    """Explain a field or application: every visible item with this key (e.g. t24:ACCOUNT>CATEGORY)."""
    with tenant_transaction(eng, ctx) as conn:
        return transact.explain(conn, key)


@router.post("/v1/transact:share")
def share(body: ShareRequest, ctx: PlatformAdminCtx, eng: EngineDep, store: ObjectsDep) -> dict[str, Any]:
    """Propose client-derived Transact knowledge as shared knowledge for all clients. Refused with
    IP_NOT_CLEARED while the Temenos licence does not allow cross-client reuse."""
    with tenant_transaction(eng, ctx) as conn:
        return transact.share(conn, ctx, store, body.entity_ids)


@router.post("/v1/transact:decode")
def decode(body: DecodeRequest, ctx: Ctx, eng: EngineDep, secrets: SecretsDep) -> dict[str, Any]:
    """Decode a pasted JSON or XML record into field names and values. Nothing is stored. With a source and
    application, field names come from that installation's STANDARD.SELECTION (administrators only)."""
    fields: list[dict[str, Any]] = []
    if body.source_id is not None:
        if not ctx.principal.is_admin:
            raise ApiProblem(403, "ADMIN_REQUIRED", "Administrator required")
        if not body.application:
            raise ApiProblem(422, "VALIDATION_ERROR", "Choose the application of the record")
        with tenant_transaction(eng, ctx) as conn:
            access = t24.source_access(conn, secrets, body.source_id)
        fields = t24.describe_application(access, body.application)["fields"]
    return t24.decode(body.record, fields)


@router.post("/v1/transact/starter-knowledge")
def starter_knowledge(ctx: PlatformAdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Send Svarm-authored Transact record-format knowledge for shared review."""
    with tenant_transaction(eng, ctx) as conn:
        return transact.starter_knowledge(conn, ctx)
