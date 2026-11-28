"""Document upload and the knowledge candidates extracted from it."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import Response
from sqlalchemy import text

from gnosis.context.db import tenant_transaction
from gnosis.ingestion import documents as service
from gnosis_api.deps import AdminCtx, AssistantDep, Ctx, EngineDep, ObjectsDep, SettingsDep
from gnosis_api.problems import ApiProblem

router = APIRouter(prefix="/v1/documents", tags=["capture"])


@router.post("", status_code=201)
async def upload(
    *,
    ctx: AdminCtx,
    eng: EngineDep,
    store: ObjectsDep,
    assistant: AssistantDep,
    settings: SettingsDep,
    file: Annotated[UploadFile, File(description="PDF, Word (.docx), Markdown, text, CSV, HTML or JSON")],
    licence_id: Annotated[UUID, Form()],
    scope: Annotated[Literal["GENERIC", "PRODUCT", "SITE"], Form()] = "SITE",
    shared: Annotated[bool, Form()] = False,
    environment_id: Annotated[UUID | None, Form()] = None,
    product_id: Annotated[UUID | None, Form()] = None,
    title: Annotated[str | None, Form(max_length=300)] = None,
    classification: Annotated[
        Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"], Form()
    ] = "INTERNAL",
    use_ai: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    """Upload a document; candidate knowledge is extracted into the Inbox for people to curate and send."""
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise ApiProblem(
            413, "DOCUMENT_TOO_LARGE", "Document too large", f"maximum {settings.max_upload_mb} MB"
        )
    if not data:
        raise ApiProblem(422, "EMPTY_DOCUMENT", "The file is empty")
    opts = service.DocumentOptions(
        title=title or None,
        scope=scope,
        shared=shared,
        environment_id=environment_id,
        product_id=product_id,
        licence_id=licence_id,
        classification=classification,
        use_ai=use_ai,
    )
    with tenant_transaction(eng, ctx) as conn:
        return service.ingest_document(
            conn, ctx, store, assistant, filename=file.filename or "document.txt", data=data, opts=opts
        )


@router.get("")
def list_documents(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        return {"documents": service.list_documents(conn)}


@router.get("/{artifact_id}")
def get_document(artifact_id: UUID, ctx: Ctx, eng: EngineDep, store: ObjectsDep) -> dict[str, Any]:
    with tenant_transaction(eng, ctx) as conn:
        found = service.get_document(conn, store, artifact_id)
    if found is None:
        raise ApiProblem(404, "NOT_FOUND", "Document not found")
    return found


@router.get("/{artifact_id}/file")
def download(artifact_id: UUID, ctx: Ctx, eng: EngineDep, store: ObjectsDep) -> Response:
    with tenant_transaction(eng, ctx) as conn:
        row = conn.execute(
            text(
                "SELECT object_key, mime_type, original_filename FROM source_artifact WHERE artifact_id = :id"
            ),
            {"id": artifact_id},
        ).first()
    if row is None or not store.exists(row.object_key):
        raise ApiProblem(404, "NOT_FOUND", "Document not found")
    name = (row.original_filename or "document").replace('"', "")
    return Response(
        store.get(row.object_key),
        media_type=row.mime_type or "application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
