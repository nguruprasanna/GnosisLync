"""Bookkeeping shared by every discovery adapter: run rows, stored snapshots, superseded drafts, audit."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.capture.drafts import CaptureError
from gnosis.context import RequestContext
from gnosis.storage import ObjectStore


def load_source(conn: Connection, source_id: UUID) -> tuple[Any, dict[str, Any]]:
    """Lock an approved source; returns the row and its config."""
    src = conn.execute(
        text(
            "SELECT source_id, tenant_id, environment_id, name, connection_ref, config, status "
            "FROM source_system WHERE source_id = :id FOR UPDATE"
        ),
        {"id": source_id},
    ).first()
    if src is None:
        raise CaptureError("NOT_FOUND", "source not found")
    if src.status != "APPROVED":
        raise CaptureError("SOURCE_NOT_APPROVED", f"source is {src.status}")
    config = src.config if isinstance(src.config, dict) else json.loads(src.config)
    return src, config


def start_run(conn: Connection, ctx: RequestContext, src: Any, skill: str) -> UUID:
    run_id: UUID = conn.execute(
        text(
            "INSERT INTO discovery_run (tenant_id, source_id, skill, status, requested_by, started_at) "
            "VALUES (:t, :s, :skill, 'RUNNING', :by, now()) RETURNING run_id"
        ),
        {"t": src.tenant_id, "s": src.source_id, "skill": skill, "by": ctx.principal.principal_id},
    ).scalar_one()
    return run_id


def fail_run(conn: Connection, ctx: RequestContext, src: Any, run_id: UUID, exc: Exception) -> dict[str, Any]:
    message = str(exc).splitlines()[0][:500] if str(exc) else type(exc).__name__
    conn.execute(
        text(
            "UPDATE discovery_run SET status = 'FAILED', finished_at = now(), error = CAST(:e AS jsonb) "
            "WHERE run_id = :r"
        ),
        {"e": json.dumps({"message": message}), "r": run_id},
    )
    audit.record(
        conn, ctx, "discovery.run_failed", tenant_id=src.tenant_id, object_ref=f"discovery_run:{run_id}",
        details={"error": message},
    )  # fmt: skip
    return {"run_id": run_id, "status": "FAILED", "error": message}


def store_snapshot(
    conn: Connection,
    store: ObjectStore,
    src: Any,
    run_id: UUID,
    *,
    snapshot: dict[str, Any],
    summary: dict[str, Any],
) -> tuple[str, bytes]:
    """Keep the snapshot in the object store and record it against the run; returns (object key, sha256)."""
    snapshot["captured_at"] = datetime.now(UTC).isoformat()
    key, sha = store.put(json.dumps(snapshot, sort_keys=True).encode(), ".json")
    previous = conn.execute(
        text(
            "SELECT snapshot_id FROM snapshot WHERE source_id = :s ORDER BY "
            "(SELECT started_at FROM discovery_run r WHERE r.run_id = snapshot.run_id) DESC LIMIT 1"
        ),
        {"s": src.source_id},
    ).scalar()
    conn.execute(
        text(
            "INSERT INTO snapshot (tenant_id, run_id, source_id, object_key, sha256, previous_snapshot_id, "
            "diff_summary) VALUES (:t, :r, :s, :k, :h, :p, CAST(:d AS jsonb))"
        ),
        {
            "t": src.tenant_id,
            "r": run_id,
            "s": src.source_id,
            "k": key,
            "h": sha,
            "p": previous,
            "d": json.dumps(summary),
        },
    )
    return key, sha


def supersede(conn: Connection, prefix: str) -> int:
    """Close pending drafts of earlier runs whose batch reference starts with ``prefix``."""
    count: int = conn.execute(
        text(
            "UPDATE capture_draft SET status = 'DISCARDED', note = 'Superseded by a newer discovery run', "
            "updated_at = now() WHERE status = 'PENDING' AND left(batch_ref, length(:p)) = :p"
        ),
        {"p": prefix},
    ).rowcount
    return count


def finish_run(conn: Connection, ctx: RequestContext, src: Any, run_id: UUID, stats: dict[str, Any]) -> None:
    conn.execute(
        text(
            "UPDATE discovery_run SET status = 'SUCCEEDED', finished_at = now(), stats = CAST(:st AS jsonb) "
            "WHERE run_id = :r"
        ),
        {"st": json.dumps(stats), "r": run_id},
    )
    audit.record(
        conn, ctx, "discovery.run_succeeded", tenant_id=src.tenant_id, object_ref=f"discovery_run:{run_id}",
        details=stats,
    )  # fmt: skip
