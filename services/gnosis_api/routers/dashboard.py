"""Counts for the Studio home page."""

from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from gnosis.context.db import tenant_transaction
from gnosis_api.deps import Ctx, EngineDep

router = APIRouter(prefix="/v1", tags=["knowledge"])

_STATS = text("""
    SELECT
      (SELECT count(*) FROM entity_head WHERE verified_version IS NOT NULL) AS verified,
      (SELECT count(*) FROM entity_version WHERE status = 'UNDER_REVIEW') AS under_review,
      (SELECT count(*) FROM change_set WHERE status = 'IN_REVIEW') AS change_sets_in_review,
      (SELECT count(*) FROM capture_draft WHERE status = 'PENDING') AS pending_drafts,
      (SELECT count(*) FROM source_artifact WHERE artifact_type = 'DOCUMENT') AS documents,
      (SELECT count(*) FROM source_system) AS sources,
      (SELECT count(*) FROM knowledge_package) AS packages
""")


@router.get("/stats")
def stats(ctx: Ctx, eng: EngineDep) -> dict[str, Any]:
    """Visible knowledge at a glance (row-level security applies)."""
    with tenant_transaction(eng, ctx) as conn:
        counts = dict(conn.execute(_STATS).mappings().one())
        by_kind = conn.execute(
            text(
                "SELECT e.kind, count(*) AS n FROM knowledge_entity e JOIN entity_head h USING (entity_id) "
                "WHERE h.verified_version IS NOT NULL GROUP BY e.kind ORDER BY n DESC"
            )
        ).mappings()
        recent = conn.execute(
            text(
                "SELECT e.entity_id, e.kind, v.name, v.status, v.created_at FROM entity_version v "
                "JOIN knowledge_entity e ON e.entity_id = v.entity_id ORDER BY v.created_at DESC LIMIT 8"
            )
        ).mappings()
        return {**counts, "verified_by_kind": [dict(r) for r in by_kind], "recent": [dict(r) for r in recent]}
