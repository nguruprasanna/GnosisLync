"""Transact knowledge in the Studio: explain a field, share client-derived knowledge, starter knowledge.

* **Explain** joins every visible item with the same canonical key (``t24:ACCOUNT>CATEGORY``): the client's
  own field definition next to shared meaning, rules and mappings. Deterministic; no AI call (the Temenos
  licence does not allow external LLM processing).
* **Share with all clients** copies client-derived Transact knowledge into shared PRODUCT drafts. It is
  refused with ``IP_NOT_CLEARED`` while the "Temenos Transact metadata (client-licensed)" licence, as it
  applies to the owning client (its override, else the global row), does not allow cross-client reuse.
  Shared drafts are CANDIDATE (a person must review them) and carry evidence under
  that licence, so the distribution policy keeps checking it.
* **Starter knowledge**: Svarm-authored descriptions of the TAFJ record formats, sent for shared review.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.capture.drafts import (
    CaptureError,
    DraftContent,
    NewDraft,
    create_drafts,
    matches_current,
    send_drafts,
)
from gnosis.context import RequestContext
from gnosis.discovery.t24 import TEMENOS_LICENCE, add_evidence
from gnosis.licences import effective_licence
from gnosis.storage import ObjectStore

SHAREABLE_KINDS = ("t24_application", "t24_field")
PRODUCT_CODE = "TEMENOS_TRANSACT"


def licence_cleared(conn: Connection, tenant_id: UUID | None) -> bool:
    """Whether Transact metadata of this client may be reused across clients (its override, else global)."""
    lic = effective_licence(conn, TEMENOS_LICENCE, tenant_id)
    return bool(lic and lic.cross_client_reuse and lic.disclosure_policy != "INTERNAL_ONLY")


_CURRENT = """SELECT e.entity_id, e.tenant_id, e.scope, e.kind, e.canonical_key, e.environment_id,
       e.product_id, e.domain_codes, v.version_no, v.status, v.name, v.definition, v.attributes,
       v.epistemic_class, v.financial_significance, v.sensitivity, v.release_from, v.release_to
  FROM knowledge_entity e
  JOIN entity_head h ON h.entity_id = e.entity_id
  JOIN entity_version v ON v.version_id = coalesce(h.verified_version, h.working_version)"""


def explain(conn: Connection, canonical_key: str) -> dict[str, Any]:
    """Every visible item with this key: the client's structure and the shared meaning that joins on it."""
    rows = conn.execute(
        text(_CURRENT + " WHERE e.canonical_key = :k AND e.merged_into IS NULL ORDER BY e.scope, e.kind"),
        {"k": canonical_key},
    ).mappings()
    items = [
        {
            **dict(r),
            "shared": r["tenant_id"] is None,
            "financial_significance": str(r["financial_significance"]),
        }
        for r in rows
    ]
    return {"canonical_key": canonical_key, "items": items}


def share(
    conn: Connection, ctx: RequestContext, store: ObjectStore, entity_ids: list[UUID]
) -> dict[str, Any]:
    """Propose shared copies of client-derived Transact knowledge (needs the Temenos licence cleared)."""
    if not ctx.can_write_shared:
        raise CaptureError("SHARED_WRITE_FORBIDDEN", "only Svarm stewards share knowledge with all clients")
    if not entity_ids or len(set(entity_ids)) != len(entity_ids):
        raise CaptureError("INVALID_SELECTION", "select each item once")
    rows = (
        conn.execute(text(_CURRENT + " WHERE e.entity_id = ANY (:ids)"), {"ids": entity_ids}).mappings().all()
    )
    if len(rows) != len(entity_ids):
        raise CaptureError("NOT_FOUND", "some items were not found")
    for r in rows:
        if r["kind"] not in SHAREABLE_KINDS or r["tenant_id"] is None or r["scope"] != "PRODUCT":
            raise CaptureError("NOT_SHAREABLE", f"{r['name']!r} is not client Transact product knowledge")
    for tenant_id in sorted({r["tenant_id"] for r in rows}, key=str):
        if not licence_cleared(conn, tenant_id):
            raise CaptureError(
                "IP_NOT_CLEARED",
                "Transact metadata is client-licensed and this client's licence does not allow "
                "cross-client reuse; it stays with the client",
            )
    product_id = rows[0]["product_id"]
    record = {
        "shared": sorted(r["canonical_key"] for r in rows),
        "by": ctx.principal.subject,
        "id": str(uuid.uuid4()),
    }
    key, sha = store.put(json.dumps(record, sort_keys=True).encode(), ".json")
    artifact_id: UUID = conn.execute(
        text(
            "INSERT INTO source_artifact (tenant_id, scope, artifact_type, title, product_id, object_key, "
            "sha256, mime_type, licence_id, classification, ingest_status, uploaded_by) "
            "VALUES (NULL, 'PRODUCT', 'T24_SHARE', :title, :p, :k, :sha, 'application/json', :lic, "
            "'CONFIDENTIAL', 'EXTRACTED', :by) "
            "RETURNING artifact_id"
        ),
        {
            "title": f"Shared Transact knowledge ({len(rows)} items)",
            "p": product_id,
            "k": key,
            "sha": sha,
            "lic": TEMENOS_LICENCE,
            "by": ctx.principal.principal_id,
        },
    ).scalar_one()
    drafts: list[NewDraft] = []
    evidence: list[UUID | None] = []
    unchanged = 0
    for r in rows:
        content = DraftContent(
            kind=r["kind"],
            scope="PRODUCT",
            shared=True,
            product_id=r["product_id"],
            canonical_key=r["canonical_key"],
            name=r["name"],
            definition=r["definition"],
            attributes=r["attributes"] or {},
            domain_codes=list(r["domain_codes"]),
            epistemic_class=r["epistemic_class"],
            financial_significance=str(r["financial_significance"]),  # type: ignore[arg-type]
            status="CANDIDATE",
            sensitivity=r["sensitivity"],
            release_from=r["release_from"],
            release_to=r["release_to"],
        )
        if matches_current(conn, None, content):
            unchanged += 1
            continue
        drafts.append(NewDraft(content=content, excerpt=f"Shared from client knowledge {r['canonical_key']}"))
        evidence.append(
            add_evidence(
                conn,
                None,
                artifact_id,
                # the client whose licence the shared copy was derived under (distribution checks it)
                {"canonical_key": r["canonical_key"], "origin_tenant": str(r["tenant_id"])},
                r["canonical_key"],
            )
        )
    batch_ref = f"transact:share:{artifact_id}"
    ids = create_drafts(
        conn, ctx, drafts, source="API", batch_ref=batch_ref, artifact_id=artifact_id, evidence_ids=evidence
    )
    audit.record(
        conn, ctx, "transact.shared", tenant_id=None, object_ref=f"batch:{batch_ref}",
        details={"items": len(rows), "drafts": len(ids), "unchanged": unchanged},
    )  # fmt: skip
    return {"draft_ids": ids, "unchanged": unchanged, "batch_ref": batch_ref}


# ----------------------------------------------------------------------------------------------- starter
STARTER: list[dict[str, Any]] = [
    {
        "canonical_key": "t24:record-format:json",
        "name": "Transact record stored as JSON (TAFJ on PostgreSQL)",
        "definition": "Each application table has two columns: recid (the record id) and xmlrecord (jsonb). "
        "The JSON object is keyed by field number as a string. A single value is a string, a multi-value "
        "field is an array, and a sub-valued field such as LOCAL.REF is an array of arrays (local reference "
        "n is element n-1). A col_counter key records the number of field positions.",
        "attributes": {
            "storage": "JSON",
            "layout": 'single: $."2"\nmulti-value: $."3"[*]\nlocal reference n: $."20"[n-1][*]\n'
            "record id: the recid column",
            "example": '{"1": "100001", "3": ["First line", "Second line"], "20": [["A"], ["B"]], '
            '"col_counter": 20}',
        },
    },
    {
        "canonical_key": "t24:record-format:xml",
        "name": "Transact record stored as XML (older releases) [VERIFY-T24]",
        "definition": "Older releases keep the record as XML in the xmlrecord column: one element per field "
        "value named c<field number>, with m (value position) and s (sub-value position) attributes when "
        "they are not 1. Not yet confirmed on a real installation [VERIFY-T24].",
        "attributes": {
            "storage": "XML",
            "layout": 'single: /row/c2\nmulti-value: /row/c3 (m="2", m="3" ...)\n'
            'local reference n: /row/c20[@s="n"]',
            "example": '<row id="12345"><c1>100001</c1><c3>First line</c3><c3 m="2">Second line</c3></row>',
        },
    },
]


def starter_knowledge(conn: Connection, ctx: RequestContext) -> dict[str, Any]:
    """Propose the Svarm-authored record-format knowledge as shared drafts and send them for review."""
    if not ctx.can_write_shared:
        raise CaptureError("SHARED_WRITE_FORBIDDEN", "only Svarm stewards add shared starter knowledge")
    product_id = conn.execute(
        text("SELECT product_id FROM product WHERE code = :c"), {"c": PRODUCT_CODE}
    ).scalar()
    if product_id is None:
        raise CaptureError("NOT_FOUND", f"product {PRODUCT_CODE} is not registered")
    pending = set(
        conn.execute(
            text(
                "SELECT proposal->>'canonical_key' FROM capture_draft WHERE status = 'PENDING' "
                "AND batch_ref = 'transact:starter'"
            )
        ).scalars()
    )
    drafts = []
    for item in STARTER:
        content = DraftContent(
            kind="t24_record_format",
            scope="PRODUCT",
            shared=True,
            product_id=product_id,
            domain_codes=["DATA"],
            status="CANDIDATE",
            sensitivity="INTERNAL",
            **item,
        )
        if item["canonical_key"] in pending or matches_current(conn, None, content):
            continue
        drafts.append(NewDraft(content=content, excerpt="Svarm-authored"))
    if not drafts:
        return {"draft_ids": [], "sent": None}
    ids = create_drafts(conn, ctx, drafts, source="API", batch_ref="transact:starter")
    sent = send_drafts(conn, ctx, ids, title="Transact record formats (Svarm starter knowledge)")
    return {"draft_ids": ids, "sent": sent}
