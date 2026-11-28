"""Document ingestion: upload → text → candidate knowledge → inbox drafts (docs/architecture/06, stages 0-4).

The original file and its extracted text are stored content-addressed; the database keeps the artefact
record (licence, classification, scope) and one evidence row per candidate, so every proposal a reviewer sees
points at the exact passage it came from. Nothing becomes knowledge until people approve it in review.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.capture.drafts import CaptureError, DraftContent, NewDraft, create_drafts
from gnosis.context import RequestContext
from gnosis.ingestion.extract import Candidate, extract_candidates
from gnosis.ingestion.llm import Assistant, AssistantError
from gnosis.ingestion.text import UnsupportedDocument, extract_text, mime_for
from gnosis.knowledge.lifecycle import Basis
from gnosis.knowledge.registry import Scope
from gnosis.storage import ObjectStore


class DocumentOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=300)
    scope: Scope = "SITE"
    shared: bool = False
    environment_id: UUID | None = None
    product_id: UUID | None = None
    licence_id: UUID
    classification: Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"] = "INTERNAL"
    use_ai: bool = True


def _tenant_for(ctx: RequestContext, opts: DocumentOptions) -> UUID | None:
    if opts.scope in {"GENERIC", "SVARM_INTERNAL"} or (opts.scope == "PRODUCT" and opts.shared):
        if not ctx.can_write_shared:
            raise CaptureError("SHARED_WRITE_FORBIDDEN", "you may not add shared (generic) documents")
        return None
    if len(ctx.tenant_ids) != 1:
        raise CaptureError("TENANT_REQUIRED", "select one organisation for this document")
    return next(iter(ctx.tenant_ids))


def _fit_kind(kind: str, scope: str, allowed: dict[str, list[str]]) -> str:
    if scope in allowed.get(kind, []):
        return kind
    for fallback in ("business_rule", "glossary_term"):
        if scope in allowed.get(fallback, []):
            return fallback
    return kind  # pragma: no cover - glossary_term allows every scope that documents can have


def ingest_document(
    conn: Connection,
    ctx: RequestContext,
    store: ObjectStore,
    assistant: Assistant | None,
    *,
    filename: str,
    data: bytes,
    opts: DocumentOptions,
) -> dict[str, Any]:
    tenant_id = _tenant_for(ctx, opts)
    try:
        mime_for(filename)
        extracted = extract_text(filename, data)
    except UnsupportedDocument as exc:
        raise CaptureError("UNSUPPORTED_DOCUMENT", str(exc)) from exc
    if not extracted.text.strip():
        raise CaptureError("EMPTY_DOCUMENT", "no text could be extracted (scanned PDFs need OCR first)")
    licence = conn.execute(
        text("SELECT name, external_llm_allowed FROM licence_policy WHERE licence_id = :l"),
        {"l": opts.licence_id},
    ).first()
    if licence is None:
        raise CaptureError("NOT_FOUND", "licence policy not found")
    sha = hashlib.sha256(data).digest()
    existing = conn.execute(
        text(
            "SELECT artifact_id FROM source_artifact WHERE tenant_id IS NOT DISTINCT FROM :t AND sha256 = :s"
        ),
        {"t": tenant_id, "s": sha},
    ).first()
    if existing is not None:
        raise CaptureError("DOCUMENT_EXISTS", f"this file was already uploaded (document {existing[0]})")

    suffix = "." + filename.rsplit(".", 1)[-1] if "." in filename else ""
    object_key, _ = store.put(data, suffix)
    text_key, _ = store.put(extracted.text.encode(), ".txt")

    method = "RULES"
    candidates: list[Candidate]
    notes: list[str] = []
    if opts.use_ai and assistant is not None and licence.external_llm_allowed:
        try:
            candidates = assistant.extract(extracted.text, opts.title or filename)
            method = "AI"
        except AssistantError as exc:
            notes.append(f"AI extraction failed ({exc}); rule-based extraction used instead")
            candidates = extract_candidates(extracted.text)
    else:
        if opts.use_ai and assistant is not None:
            notes.append("licence does not allow external AI processing; rule-based extraction used")
        candidates = extract_candidates(extracted.text)

    title = (opts.title or filename).strip()[:300]
    stats = {
        "characters": len(extracted.text),
        "pages": extracted.pages,
        "candidates": len(candidates),
        "method": method,
        "notes": notes,
    }
    artifact_id: UUID = conn.execute(
        text(
            "INSERT INTO source_artifact (tenant_id, scope, artifact_type, title, product_id, "
            "environment_id, object_key, sha256, mime_type, licence_id, classification, ingest_status, "
            "uploaded_by, original_filename, size_bytes, text_object_key, stats) "
            "VALUES (:t, :scope, 'DOCUMENT', :title, :p, :e, :key, :sha, :mime, :lic, :cls, 'EXTRACTED', "
            ":by, :fn, :size, :tkey, CAST(:stats AS jsonb)) RETURNING artifact_id"
        ),
        {
            "t": tenant_id,
            "scope": opts.scope,
            "title": title,
            "p": opts.product_id,
            "e": opts.environment_id if opts.scope == "SITE" else None,
            "key": object_key,
            "sha": sha,
            "mime": extracted.mime_type,
            "lic": opts.licence_id,
            "cls": opts.classification,
            "by": ctx.principal.principal_id,
            "fn": filename[:300],
            "size": len(data),
            "tkey": text_key,
            "stats": json.dumps(stats),
        },
    ).scalar_one()

    allowed = {
        r.kind: list(r.allowed_scopes)
        for r in conn.execute(text("SELECT kind, allowed_scopes FROM entity_kind"))
    }
    basis = Basis.AI_INFERRED if method == "AI" else Basis.DOCUMENTATION
    drafts: list[NewDraft] = []
    evidence_ids: list[UUID | None] = []
    for c in candidates:
        excerpt = c.excerpt or c.definition
        start = extracted.text.find(excerpt) if excerpt else -1
        locator = {"char_start": start, "char_end": start + len(excerpt)} if start >= 0 else {"quoted": True}
        if c.attributes.get("section"):
            locator["section"] = c.attributes["section"]
        evidence_id: UUID = conn.execute(
            text(
                "INSERT INTO evidence (tenant_id, artifact_id, locator, excerpt_sha256, extracted_by) "
                "VALUES (:t, :a, CAST(:loc AS jsonb), :h, :by) RETURNING evidence_id"
            ),
            {
                "t": tenant_id,
                "a": artifact_id,
                "loc": json.dumps(locator),
                "h": hashlib.sha256(excerpt.encode()).digest(),
                "by": "ai:" + method.lower() if method == "AI" else "rules:extract/1",
            },
        ).scalar_one()
        evidence_ids.append(evidence_id)
        drafts.append(
            NewDraft(
                content=DraftContent(
                    kind=_fit_kind(c.kind, opts.scope, allowed),
                    scope=opts.scope,
                    shared=opts.shared,
                    environment_id=opts.environment_id if opts.scope == "SITE" else None,
                    product_id=opts.product_id,
                    name=c.name[:500],
                    definition=c.definition[:20000] or None,
                    attributes=c.attributes,
                    domain_codes=c.domain_codes,
                    financial_significance=c.financial_significance,  # type: ignore[arg-type]
                    epistemic_class=c.epistemic_class,  # type: ignore[arg-type]
                    verification_basis=basis,
                    confidence=c.confidence,
                    sensitivity="CONFIDENTIAL"
                    if opts.classification == "RESTRICTED"
                    else opts.classification,
                ),
                excerpt=excerpt[:20000],
            )
        )
    draft_ids = create_drafts(
        conn,
        ctx,
        drafts,
        source="DOCUMENT",
        batch_ref=f"document:{artifact_id}",
        artifact_id=artifact_id,
        evidence_ids=evidence_ids,
    )
    audit.record(
        conn,
        ctx,
        "document.ingested",
        tenant_id=tenant_id,
        object_ref=f"artifact:{artifact_id}",
        details={"filename": filename[:300], "candidates": len(draft_ids), "method": method},
    )
    return {"artifact_id": artifact_id, "title": title, "drafts": len(draft_ids), **stats}


_DOC_COLUMNS = (
    "a.artifact_id, a.tenant_id, a.scope, a.title, a.original_filename, a.mime_type, a.size_bytes, "
    "a.classification, a.ingest_status, a.uploaded_at, a.stats, a.environment_id, l.name AS licence_name, "
    "(SELECT count(*) FROM capture_draft d WHERE d.artifact_id = a.artifact_id AND d.status = 'PENDING') "
    "AS pending_drafts, "
    "(SELECT count(*) FROM capture_draft d WHERE d.artifact_id = a.artifact_id AND d.status = 'SENT') "
    "AS sent_drafts"
)


def list_documents(conn: Connection, limit: int = 200) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            f"SELECT {_DOC_COLUMNS} FROM source_artifact a JOIN licence_policy l USING (licence_id) "  # noqa: S608
            "WHERE a.artifact_type = 'DOCUMENT' ORDER BY a.uploaded_at DESC LIMIT :n"
        ),
        {"n": limit},
    ).mappings()
    return [dict(r) for r in rows]


def get_document(conn: Connection, store: ObjectStore, artifact_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            f"SELECT {_DOC_COLUMNS}, a.text_object_key FROM source_artifact a "  # noqa: S608
            "JOIN licence_policy l USING (licence_id) WHERE a.artifact_id = :id"
        ),
        {"id": artifact_id},
    ).mappings().first()  # fmt: skip
    if row is None:
        return None
    out = dict(row)
    key = out.pop("text_object_key")
    out["text"] = store.get(key).decode("utf-8", errors="replace") if key and store.exists(key) else ""
    return out
