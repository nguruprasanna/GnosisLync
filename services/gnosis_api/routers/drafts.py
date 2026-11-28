"""The capture inbox: drafts from widgets, documents, chat, discovery and API clients (see gnosis.capture)."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from gnosis.capture import drafts as service
from gnosis.context.db import tenant_transaction
from gnosis_api.deps import AdminCtx, Ctx, EngineDep
from gnosis_api.problems import ApiProblem

router = APIRouter(prefix="/v1/drafts", tags=["capture"])


class CreateDraftsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    drafts: list[service.NewDraft] = Field(min_length=1, max_length=500)
    source: Literal["FORM", "API"] = "API"
    batch_ref: str | None = Field(default=None, max_length=200)
    send: bool = False
    title: str | None = Field(default=None, max_length=300)


class UpdateDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: service.DraftContent
    note: str | None = Field(default=None, max_length=2000)


class SelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_ids: list[UUID] = Field(min_length=1, max_length=5000)
    reason: str | None = Field(default=None, max_length=2000)


class SendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_ids: list[UUID] = Field(min_length=1, max_length=5000)
    title: str | None = Field(default=None, max_length=300)
    submit: bool = True


@router.post("", status_code=201)
def create(body: CreateDraftsRequest, ctx: AdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Add knowledge drafts. With ``send: true`` they go straight into review as one change set."""
    with tenant_transaction(eng, ctx) as conn:
        ids = service.create_drafts(conn, ctx, body.drafts, source=body.source, batch_ref=body.batch_ref)
        sent = service.send_drafts(conn, ctx, ids, title=body.title) if body.send else None
        return {"draft_ids": ids, "sent": sent}


@router.get("")
def list_drafts(
    *,
    ctx: Ctx,
    eng: EngineDep,
    status: Annotated[Literal["PENDING", "SENT", "DISCARDED", "ALL"], Query()] = "PENDING",
    source: Annotated[str | None, Query(max_length=20)] = None,
    batch_ref: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 500,
) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {
            "drafts": service.list_drafts(
                conn,
                status=None if status == "ALL" else status,
                source=source,
                batch_ref=batch_ref,
                limit=limit,
            ),
            "pending_by_source": service.counts(conn),
        }


@router.get("/{draft_id}")
def get(draft_id: UUID, ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        found = service.get_draft(conn, draft_id)
    if found is None:
        raise ApiProblem(404, "NOT_FOUND", "Draft not found")
    return found


@router.put("/{draft_id}")
def update(draft_id: UUID, body: UpdateDraftRequest, ctx: AdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        service.update_draft(conn, ctx, draft_id, body.content, body.note)
        found = service.get_draft(conn, draft_id)
    assert found is not None  # noqa: S101 - just updated
    return found


@router.post(":discard")
def discard(body: SelectionRequest, ctx: AdminCtx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"discarded": service.discard_drafts(conn, ctx, body.draft_ids, body.reason)}


@router.post(":send")
def send(body: SendRequest, ctx: AdminCtx, eng: EngineDep) -> dict[str, Any]:
    """Send drafts into review: one change set per organisation (or shared), submitted unless ``submit`` is
    false. Reviewers then approve or reject each item in the Review workflow."""
    with tenant_transaction(eng, ctx) as conn:
        return service.send_drafts(conn, ctx, body.draft_ids, title=body.title, submit=body.submit)
