"""Licence policies and per-client overrides.

The global ``licence_policy`` row is the default (for Transact metadata: based on the model bank, no
cross-client reuse). A client (tenant) may have its own override in ``licence_override``, which takes
precedence for that client; NULL override columns inherit the global value. Every change is audited.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.context import RequestContext
from gnosis.knowledge.registry import KnowledgeError

_FIELDS = ("cross_client_reuse", "disclosure_policy", "external_llm_allowed")


class LicenceError(KnowledgeError):
    pass


@dataclass(frozen=True)
class EffectiveLicence:
    licence_id: UUID
    name: str
    owner: str
    cross_client_reuse: bool
    disclosure_policy: str
    external_llm_allowed: bool
    tenant_id: UUID | None
    overridden: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def effective_licence(conn: Connection, licence_id: UUID, tenant_id: UUID | None) -> EffectiveLicence | None:
    """The licence as it applies to ``tenant_id``: its override (if any) over the global row.

    Resolved by the SECURITY DEFINER function ``gnosis_effective_licence``, so the answer does not depend on
    which overrides the caller may read (a policy check for client A gives the same result whoever asks)."""
    row = conn.execute(
        text("SELECT * FROM gnosis_effective_licence(:l, CAST(:t AS uuid))"),
        {"l": licence_id, "t": tenant_id},
    ).first()
    if row is None:
        return None
    return EffectiveLicence(
        licence_id=row.licence_id,
        name=row.name,
        owner=row.owner,
        cross_client_reuse=row.cross_client_reuse,
        disclosure_policy=row.disclosure_policy,
        external_llm_allowed=row.external_llm_allowed,
        tenant_id=tenant_id,
        overridden=row.overridden,
    )


def _global(conn: Connection, licence_id: UUID, *, lock: bool = False) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT licence_id, name, owner, cross_client_reuse, disclosure_policy, external_llm_allowed "
            "FROM licence_policy WHERE licence_id = :l" + (" FOR UPDATE" if lock else "")
        ),
        {"l": licence_id},
    ).mappings().first()  # fmt: skip
    if row is None:
        raise LicenceError("NOT_FOUND", "licence not found")
    return dict(row)


def _override(conn: Connection, licence_id: UUID, tenant_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT cross_client_reuse, disclosure_policy, external_llm_allowed FROM licence_override "
            "WHERE licence_id = :l AND tenant_id = :t"
        ),
        {"l": licence_id, "t": tenant_id},
    ).mappings().first()  # fmt: skip
    return dict(row) if row else None


def update_global(
    conn: Connection, ctx: RequestContext, licence_id: UUID, cross_client_reuse: bool
) -> dict[str, Any]:
    before = _global(conn, licence_id, lock=True)
    conn.execute(
        text("UPDATE licence_policy SET cross_client_reuse = :c WHERE licence_id = :l"),
        {"c": cross_client_reuse, "l": licence_id},
    )
    after = _global(conn, licence_id)
    audit.record(
        conn, ctx, "licence.updated", tenant_id=None, object_ref=f"licence:{licence_id}",
        details={"name": before["name"], "before": {k: before[k] for k in _FIELDS},
                 "after": {k: after[k] for k in _FIELDS}},
    )  # fmt: skip
    return after


def set_override(
    conn: Connection, ctx: RequestContext, licence_id: UUID, tenant_id: UUID, values: dict[str, Any]
) -> dict[str, Any]:
    """Create or replace a client's override (NULL values inherit the global licence)."""
    lic = _global(conn, licence_id)
    before = _override(conn, licence_id, tenant_id)
    new = {k: values.get(k) for k in _FIELDS}
    conn.execute(
        text(
            "INSERT INTO licence_override (licence_id, tenant_id, cross_client_reuse, disclosure_policy, "
            "external_llm_allowed, updated_by) VALUES (:l, :t, :c, :d, :x, :by) "
            "ON CONFLICT (licence_id, tenant_id) DO UPDATE SET "
            "cross_client_reuse = EXCLUDED.cross_client_reuse, "
            "disclosure_policy = EXCLUDED.disclosure_policy, "
            "external_llm_allowed = EXCLUDED.external_llm_allowed, "
            "updated_by = EXCLUDED.updated_by, updated_at = now()"
        ),
        {
            "l": licence_id,
            "t": tenant_id,
            "c": new["cross_client_reuse"],
            "d": new["disclosure_policy"],
            "x": new["external_llm_allowed"],
            "by": ctx.principal.principal_id,
        },
    )
    audit.record(
        conn, ctx, "licence.override_set", tenant_id=None, object_ref=f"licence:{licence_id}",
        details={"name": lic["name"], "tenant_id": str(tenant_id), "before": before, "after": new},
    )  # fmt: skip
    found = effective_licence(conn, licence_id, tenant_id)
    assert found is not None  # noqa: S101 - the licence exists (checked above)
    return found.as_dict()


def clear_override(
    conn: Connection, ctx: RequestContext, licence_id: UUID, tenant_id: UUID
) -> dict[str, Any]:
    lic = _global(conn, licence_id)
    before = _override(conn, licence_id, tenant_id)
    if before is None:
        raise LicenceError("NOT_FOUND", "this organisation has no override for the licence")
    conn.execute(
        text("DELETE FROM licence_override WHERE licence_id = :l AND tenant_id = :t"),
        {"l": licence_id, "t": tenant_id},
    )
    audit.record(
        conn, ctx, "licence.override_cleared", tenant_id=None, object_ref=f"licence:{licence_id}",
        details={"name": lic["name"], "tenant_id": str(tenant_id), "before": before, "after": None},
    )  # fmt: skip
    found = effective_licence(conn, licence_id, tenant_id)
    assert found is not None  # noqa: S101 - the licence exists (checked above)
    return found.as_dict()


def list_overrides(conn: Connection, licence_id: UUID) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT o.tenant_id, t.code AS tenant_code, o.cross_client_reuse, o.disclosure_policy, "
            "o.external_llm_allowed, o.updated_at FROM licence_override o "
            "LEFT JOIN tenant t ON t.tenant_id = o.tenant_id WHERE o.licence_id = :l ORDER BY t.code"
        ),
        {"l": licence_id},
    ).mappings()
    return [dict(r) for r in rows]
