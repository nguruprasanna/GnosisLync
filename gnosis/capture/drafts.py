"""The capture inbox: proposed knowledge waiting to be curated and sent into review.

Every way of adding knowledge — widgets, documents, chat, database discovery, API — creates *drafts*. A draft
is not knowledge yet: a person edits or discards it and then *sends* a selection, which becomes a change set
in the review workflow (``gnosis.review.service``). Only reviewers with the right authority, never the author
and never a service account, can make it VERIFIED. Drafts that match existing knowledge become UPDATE
proposals against the current version; drafts identical to current knowledge are closed as unchanged.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.context import RequestContext
from gnosis.knowledge.lifecycle import Basis, Significance
from gnosis.knowledge.registry import (
    EpistemicClass,
    KnowledgeError,
    Scope,
    VersionContent,
    parse_significance,
)
from gnosis.review import service as review
from gnosis.review.service import Materiality

Source = Literal["FORM", "CHAT", "DOCUMENT", "DISCOVERY", "API", "PACKAGE"]
FINANCIAL_KINDS = frozenset({"business_rule", "calculation", "site_rule", "mapping", "regulation"})


class CaptureError(KnowledgeError):
    pass


class DraftContent(BaseModel):
    """What a draft proposes. Mirrors a change-set CREATE item with friendlier defaults."""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, max_length=100)
    scope: Scope = "SITE"
    shared: bool = False  # PRODUCT scope only: shared product knowledge instead of the selected tenant's
    environment_id: UUID | None = None
    product_id: UUID | None = None
    canonical_key: str | None = Field(default=None, max_length=500)
    name: str = Field(min_length=1, max_length=500)
    definition: str | None = Field(default=None, max_length=20000)
    attributes: dict[str, Any] = Field(default_factory=dict)
    domain_codes: list[str] = Field(default_factory=list, max_length=20)
    epistemic_class: EpistemicClass = "FACT"
    financial_significance: Literal["NONE", "LOW", "MEDIUM", "HIGH"] = "NONE"
    materiality: Materiality | None = None
    status: Literal["CANDIDATE", "OBSERVED"] = "CANDIDATE"
    verification_basis: Basis | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    sensitivity: Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"] = "INTERNAL"
    release_from: int | None = None
    release_to: int | None = None

    @field_validator("domain_codes")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return sorted({d.strip().upper() for d in v if d.strip()})

    @field_validator("attributes")
    @classmethod
    def _clean(cls, v: dict[str, Any]) -> dict[str, Any]:
        return {k: val for k, val in v.items() if val not in (None, "", [], {})}

    def key(self) -> str:
        if self.canonical_key:
            return self.canonical_key
        prefix = "site:" if self.scope == "SITE" else ""
        return f"{prefix}{self.kind}:{slug(self.name)}"

    def effective_materiality(self) -> Materiality:
        if self.materiality:
            return self.materiality
        if parse_significance(self.financial_significance) >= Significance.MEDIUM:
            return "FINANCIAL"
        return "SEMANTIC" if self.kind in FINANCIAL_KINDS else "DESCRIPTIVE"

    def version(self) -> VersionContent:
        return VersionContent(
            status=self.status,
            name=self.name,
            definition=self.definition,
            attributes=self.attributes,
            release_from=self.release_from,
            release_to=self.release_to,
            epistemic_class=self.epistemic_class,
            verification_basis=self.verification_basis,
            financial_significance=parse_significance(self.financial_significance),
            confidence=self.confidence,
            sensitivity=self.sensitivity,
        )


class NewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: DraftContent
    excerpt: str | None = Field(default=None, max_length=20000)
    note: str | None = Field(default=None, max_length=2000)


def slug(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return s[:120] or "item"


# ----------------------------------------------------------------------------------------------- create
def _draft_tenant(ctx: RequestContext, content: DraftContent) -> UUID | None:
    shared = content.scope in {"GENERIC", "SVARM_INTERNAL"} or (content.scope == "PRODUCT" and content.shared)
    if shared:
        if not ctx.can_write_shared:
            raise CaptureError("SHARED_WRITE_FORBIDDEN", "you may not propose shared (generic) knowledge")
        return None
    if len(ctx.tenant_ids) != 1:
        raise CaptureError("TENANT_REQUIRED", "select one organisation (X-Gnosis-Tenant) for this knowledge")
    return next(iter(ctx.tenant_ids))


def validate_content(conn: Connection, ctx: RequestContext, content: DraftContent) -> UUID | None:
    """Check the draft against the catalogue and topology; returns the tenant it belongs to."""
    tenant_id = _draft_tenant(ctx, content)
    kind = conn.execute(
        text("SELECT allowed_scopes FROM entity_kind WHERE kind = :k"), {"k": content.kind}
    ).first()
    if kind is None:
        raise CaptureError("UNKNOWN_ENTITY_KIND", f"knowledge kind {content.kind!r} is not registered")
    if content.scope not in kind[0]:
        raise CaptureError(
            "SCOPE_NOT_ALLOWED", f"{content.kind} cannot be {content.scope}; allowed: {', '.join(kind[0])}"
        )
    if content.scope == "SITE":
        if content.environment_id is None:
            raise CaptureError("ENVIRONMENT_REQUIRED", "site knowledge needs an environment")
        env = conn.execute(
            text("SELECT tenant_id FROM environment WHERE environment_id = :e"), {"e": content.environment_id}
        ).first()
        if env is None or env[0] != tenant_id:
            raise CaptureError("NOT_FOUND", "environment not found in the selected organisation")
    elif content.environment_id is not None:
        raise CaptureError("SCOPE_TARGET_MISMATCH", "only SITE knowledge has an environment")
    if content.domain_codes:
        known = set(
            conn.execute(
                text("SELECT code FROM knowledge_domain WHERE code = ANY (:c)"), {"c": content.domain_codes}
            ).scalars()
        )
        unknown = sorted(set(content.domain_codes) - known)
        if unknown:
            raise CaptureError("UNKNOWN_DOMAIN", f"unknown domain(s): {', '.join(unknown)}")
    content.version()  # lifecycle checks (e.g. OBSERVED needs a deterministic basis)
    return tenant_id


def create_drafts(
    conn: Connection,
    ctx: RequestContext,
    drafts: list[NewDraft],
    *,
    source: Source,
    batch_ref: str | None = None,
    artifact_id: UUID | None = None,
    evidence_ids: list[UUID | None] | None = None,
) -> list[UUID]:
    ids: list[UUID] = []
    tenants: set[UUID | None] = set()
    for i, d in enumerate(drafts):
        tenant_id = validate_content(conn, ctx, d.content)
        tenants.add(tenant_id)
        draft_id: UUID = conn.execute(
            text(
                "INSERT INTO capture_draft (tenant_id, source, batch_ref, artifact_id, evidence_id, excerpt, "
                "proposal, note, created_by, created_by_name) VALUES (:t, :s, :b, :a, :ev, :x, "
                "CAST(:p AS jsonb), :n, :by, :name) RETURNING draft_id"
            ),
            {
                "t": tenant_id,
                "s": source,
                "b": batch_ref,
                "a": artifact_id,
                "ev": evidence_ids[i] if evidence_ids else None,
                "x": d.excerpt,
                "p": d.content.model_dump_json(),
                "n": d.note,
                "by": ctx.principal.principal_id,
                "name": ctx.principal.display_name or ctx.principal.subject,
            },
        ).scalar_one()
        ids.append(draft_id)
    for tenant_id in tenants:
        audit.record(
            conn,
            ctx,
            "capture.drafts_created",
            tenant_id=tenant_id,
            object_ref=f"batch:{batch_ref}" if batch_ref else None,
            details={"source": source, "count": len(ids)},
        )
    return ids


# ----------------------------------------------------------------------------------------------- read
_DRAFT_COLUMNS = (
    "d.draft_id, d.tenant_id, d.source, d.batch_ref, d.artifact_id, d.evidence_id, d.excerpt, d.proposal, "
    "d.status, d.change_set_id, d.note, d.created_by_name, d.created_at, d.updated_at, "
    "a.title AS artifact_title"
)


def list_drafts(
    conn: Connection,
    *,
    status: str | None = "PENDING",
    source: str | None = None,
    batch_ref: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            f"SELECT {_DRAFT_COLUMNS} FROM capture_draft d "  # noqa: S608 - fixed column list
            "LEFT JOIN source_artifact a ON a.artifact_id = d.artifact_id "
            "WHERE (CAST(:st AS text) IS NULL OR d.status = :st) "
            "AND (CAST(:src AS text) IS NULL OR d.source = :src) "
            "AND (CAST(:b AS text) IS NULL OR d.batch_ref = :b) "
            "ORDER BY d.created_at DESC, d.draft_id LIMIT :n"
        ),
        {"st": status, "src": source, "b": batch_ref, "n": limit},
    ).mappings()
    return [dict(r) for r in rows]


def get_draft(conn: Connection, draft_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            f"SELECT {_DRAFT_COLUMNS} FROM capture_draft d "  # noqa: S608 - fixed column list
            "LEFT JOIN source_artifact a ON a.artifact_id = d.artifact_id WHERE d.draft_id = :id"
        ),
        {"id": draft_id},
    ).mappings().first()  # fmt: skip
    return dict(row) if row else None


def counts(conn: Connection) -> dict[str, int]:
    rows = conn.execute(
        text("SELECT source, count(*) FROM capture_draft WHERE status = 'PENDING' GROUP BY 1")
    )
    return {r[0]: int(r[1]) for r in rows}


# ----------------------------------------------------------------------------------------------- edit
def _lock_pending(conn: Connection, draft_id: UUID) -> Any:
    row = conn.execute(
        text("SELECT draft_id, tenant_id, status FROM capture_draft WHERE draft_id = :id FOR UPDATE"),
        {"id": draft_id},
    ).first()
    if row is None:
        raise CaptureError("NOT_FOUND", "draft not found")
    if row.status != "PENDING":
        raise CaptureError("DRAFT_NOT_PENDING", f"draft is {row.status}")
    return row


def update_draft(
    conn: Connection, ctx: RequestContext, draft_id: UUID, content: DraftContent, note: str | None = None
) -> None:
    row = _lock_pending(conn, draft_id)
    tenant_id = validate_content(conn, ctx, content)
    if tenant_id != row.tenant_id:
        raise CaptureError("SCOPE_TARGET_MISMATCH", "a draft cannot move between organisations or shared")
    conn.execute(
        text(
            "UPDATE capture_draft SET proposal = CAST(:p AS jsonb), note = coalesce(:n, note), "
            "updated_at = now() WHERE draft_id = :id"
        ),
        {"p": content.model_dump_json(), "n": note, "id": draft_id},
    )


def discard_drafts(conn: Connection, ctx: RequestContext, draft_ids: list[UUID], reason: str | None) -> int:
    n = 0
    for draft_id in draft_ids:
        row = _lock_pending(conn, draft_id)
        conn.execute(
            text(
                "UPDATE capture_draft SET status = 'DISCARDED', note = coalesce(:r, note), "
                "updated_at = now() WHERE draft_id = :id"
            ),
            {"r": reason, "id": draft_id},
        )
        audit.record(
            conn, ctx, "capture.draft_discarded", tenant_id=row.tenant_id, object_ref=f"draft:{draft_id}"
        )
        n += 1
    return n


# ----------------------------------------------------------------------------------------------- send
def matches_current(conn: Connection, tenant_id: UUID | None, content: DraftContent) -> bool:
    """True when ``content`` is identical to the entity's current version (nothing to propose)."""
    existing = _existing(conn, tenant_id, content)
    return existing is not None and bytes(existing.content_hash) == content.version().content_hash(
        content.key()
    )


def _existing(conn: Connection, tenant_id: UUID | None, c: DraftContent) -> Any:
    return conn.execute(
        text(
            "SELECT e.entity_id, coalesce(h.verified_version, h.working_version) AS current, v.content_hash, "
            "v.status FROM knowledge_entity e JOIN entity_head h ON h.entity_id = e.entity_id "
            "JOIN entity_version v ON v.version_id = coalesce(h.verified_version, h.working_version) "
            "WHERE e.tenant_id IS NOT DISTINCT FROM :t AND e.environment_id IS NOT DISTINCT FROM :e "
            "AND e.kind = :k AND e.canonical_key = :key"
        ),
        {"t": tenant_id, "e": c.environment_id, "k": c.kind, "key": c.key()},
    ).first()


def send_drafts(  # noqa: PLR0912 - grouping, dedupe, create/update/unchanged in one pass
    conn: Connection,
    ctx: RequestContext,
    draft_ids: list[UUID],
    *,
    title: str | None = None,
    submit: bool = True,
) -> dict[str, Any]:
    """Turn drafts into change sets (one per organisation / shared); by default submit them for review."""
    if not draft_ids or len(set(draft_ids)) != len(draft_ids):
        raise CaptureError("INVALID_SELECTION", "select each draft once")
    by_tenant: dict[UUID | None, list[tuple[UUID, DraftContent, UUID | None, str]]] = defaultdict(list)
    for draft_id in draft_ids:
        row = _lock_pending(conn, draft_id)
        full = conn.execute(
            text("SELECT proposal, evidence_id, source FROM capture_draft WHERE draft_id = :id"),
            {"id": draft_id},
        ).one()
        proposal = full.proposal if isinstance(full.proposal, dict) else json.loads(full.proposal)
        content = DraftContent.model_validate(proposal)
        if validate_content(conn, ctx, content) != row.tenant_id:
            raise CaptureError("SCOPE_TARGET_MISMATCH", "the selected organisation does not own this draft")
        by_tenant[row.tenant_id].append((draft_id, content, full.evidence_id, full.source))

    results: list[dict[str, Any]] = []
    unchanged: list[UUID] = []
    for tenant_id, entries in by_tenant.items():
        seen: dict[tuple[str, str, str], str] = {}
        items: list[review.CreateItem | review.UpdateItem] = []
        sent: list[tuple[UUID, DraftContent, UUID | None]] = []
        for draft_id, c, evidence_id, _source in entries:
            ident = (c.kind, c.key(), str(c.environment_id))
            if ident in seen:
                raise CaptureError(
                    "DUPLICATE_IN_SELECTION", f"{c.name!r} and {seen[ident]!r} would create the same item"
                )
            seen[ident] = c.name
            version = c.version()
            existing = _existing(conn, tenant_id, c)
            if existing is not None and bytes(existing.content_hash) == version.content_hash(c.key()):
                unchanged.append(draft_id)
                continue
            if existing is not None:
                items.append(
                    review.UpdateItem(
                        op="UPDATE",
                        entity_id=existing.entity_id,
                        base_version_id=existing.current,
                        materiality=c.effective_materiality(),
                        version=version,
                    )
                )
            else:
                items.append(
                    review.CreateItem(
                        op="CREATE",
                        scope=c.scope,
                        kind=c.kind,
                        canonical_key=c.key(),
                        environment_id=c.environment_id,
                        product_id=c.product_id,
                        domain_codes=frozenset(c.domain_codes),
                        materiality=c.effective_materiality(),
                        version=version,
                    )
                )
            sent.append((draft_id, c, evidence_id))
        if not items:
            continue
        sources = sorted({s for *_x, s in entries})
        proposal = review.ChangeSetProposal(
            title=title or _default_title(sent),
            origin=f"CAPTURE_{sources[0]}" if len(sources) == 1 else "CAPTURE_MIXED",
            target="SHARED" if tenant_id is None else "TENANT",
            items=items,
        )
        cs_id = review.propose(conn, ctx, proposal, produced_by=f"capture:{ctx.principal.subject}")
        for draft_id, c, evidence_id in sent:
            if evidence_id is not None:
                _link_evidence(conn, cs_id, tenant_id, c, evidence_id)
            conn.execute(
                text(
                    "UPDATE capture_draft SET status = 'SENT', change_set_id = :cs, updated_at = now() "
                    "WHERE draft_id = :id"
                ),
                {"cs": cs_id, "id": draft_id},
            )
        status = review.submit(conn, ctx, cs_id) if submit else "OPEN"
        audit.record(
            conn,
            ctx,
            "capture.drafts_sent",
            tenant_id=tenant_id,
            object_ref=f"change_set:{cs_id}",
            details={"drafts": len(sent), "submitted": submit},
        )
        results.append({"change_set_id": cs_id, "items": len(sent), "status": status, "tenant_id": tenant_id})

    for draft_id in unchanged:
        conn.execute(
            text(
                "UPDATE capture_draft SET status = 'DISCARDED', note = 'No change: identical to current "
                "knowledge', updated_at = now() WHERE draft_id = :id"
            ),
            {"id": draft_id},
        )
    return {"change_sets": results, "unchanged": unchanged}


def _default_title(sent: list[tuple[UUID, DraftContent, UUID | None]]) -> str:
    names = [c.name for _, c, _ in sent]
    if len(names) == 1:
        return names[0][:300]
    return f"{names[0][:200]} and {len(names) - 1} more"


def _link_evidence(
    conn: Connection, cs_id: UUID, tenant_id: UUID | None, c: DraftContent, evidence_id: UUID
) -> None:
    version_id = conn.execute(
        text(
            "SELECT v.version_id FROM entity_version v JOIN knowledge_entity e ON e.entity_id = v.entity_id "
            "WHERE v.change_set_id = :cs AND e.kind = :k AND e.canonical_key = :key "
            "AND e.environment_id IS NOT DISTINCT FROM :e"
        ),
        {"cs": cs_id, "k": c.kind, "key": c.key(), "e": c.environment_id},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO evidence_link (tenant_id, entity_version_id, evidence_id, stance) "
            "VALUES (:t, :v, :ev, 'SUPPORTS')"
        ),
        {"t": tenant_id, "v": version_id, "ev": evidence_id},
    )
