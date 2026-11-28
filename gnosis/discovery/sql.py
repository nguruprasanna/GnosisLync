"""Database discovery: connect to a bank database (read-only) and let GnosisLync find its tables and columns.

Admins register a source against an environment; the connection string is stored encrypted in the secret
store and the database only keeps its ``vault://`` reference. A discovery run introspects the schema
(tables, views, columns, types, keys, comments), stores a snapshot, and proposes one inbox draft per table
and column. Drafts are OBSERVED facts with basis SOURCE_METADATA; items identical to current knowledge are
skipped, so re-running discovery only proposes what changed. Drafts from an earlier run that were never sent
are closed as superseded.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from gnosis import audit
from gnosis.capture.drafts import CaptureError, DraftContent, NewDraft, create_drafts, matches_current
from gnosis.context import RequestContext
from gnosis.knowledge.lifecycle import Basis
from gnosis.storage import ObjectStore, SecretStore

SYSTEM_SCHEMAS = frozenset({"information_schema", "pg_catalog", "pg_toast"})
ALLOWED_DRIVERS = frozenset({"postgresql", "postgresql+psycopg", "postgres"})


class NewSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    environment_id: UUID
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
    connection_url: str = Field(min_length=10, max_length=2000)
    schemas: list[str] = Field(default_factory=list, max_length=50)
    include_views: bool = True
    max_tables: int = Field(default=500, ge=1, le=5000)

    @field_validator("connection_url")
    @classmethod
    def _driver(cls, v: str) -> str:
        return normalise_url(v)


def normalise_url(url: str) -> str:
    try:
        parsed = make_url(url.strip())
    except ArgumentError as exc:
        raise ValueError("not a valid database URL") from exc
    if parsed.drivername not in ALLOWED_DRIVERS:
        raise ValueError("only PostgreSQL sources are supported (postgresql://user:password@host:port/db)")
    return parsed.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)


def _redacted(url: str) -> str:
    return make_url(url).render_as_string(hide_password=True)


def register_source(conn: Connection, ctx: RequestContext, secrets: SecretStore, src: NewSource) -> UUID:
    env = conn.execute(
        text("SELECT tenant_id FROM environment WHERE environment_id = :e"), {"e": src.environment_id}
    ).first()
    if env is None:
        raise CaptureError("NOT_FOUND", "environment not found")
    ref = secrets.put(src.connection_url)
    config = {
        "schemas": src.schemas,
        "include_views": src.include_views,
        "max_tables": src.max_tables,
        "display_url": _redacted(src.connection_url),
    }
    source_id: UUID = conn.execute(
        text(
            "INSERT INTO source_system (tenant_id, environment_id, kind, name, connection_ref, config, "
            "data_class, approved_by, approved_at, status) "
            "VALUES (:t, :e, 'SQL', :n, :ref, CAST(:cfg AS jsonb), 'METADATA_ONLY', :by, now(), 'APPROVED') "
            "RETURNING source_id"
        ),
        {
            "t": env.tenant_id,
            "e": src.environment_id,
            "n": src.name,
            "ref": ref,
            "cfg": json.dumps(config),
            "by": ctx.principal.principal_id,
        },
    ).scalar_one()
    audit.record(
        conn,
        ctx,
        "discovery.source_registered",
        tenant_id=env.tenant_id,
        object_ref=f"source:{source_id}",
        details={"name": src.name, "url": config["display_url"]},
    )
    return source_id


def set_source_status(conn: Connection, ctx: RequestContext, source_id: UUID, status: str) -> None:
    row = conn.execute(
        text("UPDATE source_system SET status = :s WHERE source_id = :id RETURNING tenant_id"),
        {"s": status, "id": source_id},
    ).first()
    if row is None:
        raise CaptureError("NOT_FOUND", "source not found")
    audit.record(
        conn, ctx, "discovery.source_status", tenant_id=row.tenant_id, object_ref=f"source:{source_id}",
        details={"status": status},
    )  # fmt: skip


def list_sources(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            """SELECT s.source_id, s.tenant_id, s.environment_id, s.kind, s.name, s.status, s.approved_at,
                      s.config->>'display_url' AS display_url, s.config->'schemas' AS schemas,
                      env.code AS env_code,
                      (SELECT row_to_json(r) FROM (
                         SELECT run_id, status, started_at, finished_at, stats, error
                         FROM discovery_run WHERE source_id = s.source_id ORDER BY started_at DESC NULLS LAST
                         LIMIT 1) r) AS last_run
               FROM source_system s JOIN environment env ON env.environment_id = s.environment_id
               ORDER BY s.name"""
        )
    ).mappings()
    return [dict(r) for r in rows]


def list_runs(conn: Connection, source_id: UUID) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT run_id, status, started_at, finished_at, stats, error FROM discovery_run "
            "WHERE source_id = :s ORDER BY started_at DESC LIMIT 50"
        ),
        {"s": source_id},
    ).mappings()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------------------------- introspect
def introspect(url: str, schemas: list[str], include_views: bool, max_tables: int) -> dict[str, Any]:
    """Read the schema of a PostgreSQL database in a read-only session. Never reads table data."""
    engine = create_engine(
        url,
        connect_args={"connect_timeout": 10, "options": "-c default_transaction_read_only=on"},
        pool_pre_ping=False,
    )
    tables: list[dict[str, Any]] = []
    try:
        insp = inspect(engine)
        wanted = schemas or [s for s in insp.get_schema_names() if s not in SYSTEM_SCHEMAS]
        for schema in wanted:
            objects = [(t, "TABLE") for t in insp.get_table_names(schema=schema)]
            if include_views:
                objects += [(v, "VIEW") for v in insp.get_view_names(schema=schema)]
            for name, obj_type in sorted(objects):
                if len(tables) >= max_tables:
                    break
                pk = set(insp.get_pk_constraint(name, schema=schema).get("constrained_columns") or [])
                fks: dict[str, str] = {}
                for fk in insp.get_foreign_keys(name, schema=schema):
                    target = f"{fk.get('referred_schema') or schema}.{fk['referred_table']}"
                    for col, ref in zip(fk["constrained_columns"], fk["referred_columns"], strict=False):
                        fks[col] = f"{target}.{ref}"
                comment = (insp.get_table_comment(name, schema=schema) or {}).get("text")
                tables.append(
                    {
                        "schema": schema,
                        "name": name,
                        "type": obj_type,
                        "comment": comment,
                        "columns": [
                            {
                                "name": c["name"],
                                "type": str(c["type"]),
                                "nullable": bool(c.get("nullable", True)),
                                "default": str(c["default"]) if c.get("default") is not None else None,
                                "comment": c.get("comment"),
                                "primary_key": c["name"] in pk,
                                "references": fks.get(c["name"]),
                            }
                            for c in insp.get_columns(name, schema=schema)
                        ],
                    }
                )
    finally:
        engine.dispose()
    return {"tables": tables, "truncated": len(tables) >= max_tables}


def _clean_key(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.$-]", "_", value)


def _drafts_for(snapshot: dict[str, Any], source_name: str, environment_id: UUID) -> list[NewDraft]:
    drafts: list[NewDraft] = []
    base = f"site:db:{_clean_key(source_name.lower())}"
    common = {
        "scope": "SITE",
        "environment_id": environment_id,
        "status": "OBSERVED",
        "verification_basis": Basis.SOURCE_METADATA,
        "domain_codes": ["DATA"],
        "confidence": 1.0,
    }
    for t in snapshot["tables"]:
        qualified = f"{t['schema']}.{t['name']}"
        cols = ", ".join(c["name"] for c in t["columns"][:12]) + ("…" if len(t["columns"]) > 12 else "")
        drafts.append(
            NewDraft(
                content=DraftContent(
                    kind="schema_object",
                    canonical_key=f"{base}:{_clean_key(qualified)}",
                    name=qualified,
                    definition=t["comment"]
                    or f"{t['type'].title()} {qualified} with {len(t['columns'])} columns ({cols}).",
                    attributes={
                        "object_type": t["type"],
                        "schema": t["schema"],
                        "source": source_name,
                        "column_count": len(t["columns"]),
                    },
                    **common,  # type: ignore[arg-type]
                ),
                excerpt=f"{t['type']} {qualified}",
            )
        )
        for c in t["columns"]:
            flags = [c["type"]]
            if not c["nullable"]:
                flags.append("not null")
            if c["primary_key"]:
                flags.append("primary key")
            if c["references"]:
                flags.append(f"references {c['references']}")
            attrs: dict[str, Any] = {
                "table": qualified,
                "data_type": c["type"],
                "nullable": c["nullable"],
                "source": source_name,
            }
            if c["primary_key"]:
                attrs["primary_key"] = True
            if c["references"]:
                attrs["references"] = c["references"]
            if c["default"]:
                attrs["default"] = c["default"]
            drafts.append(
                NewDraft(
                    content=DraftContent(
                        kind="site_field",
                        canonical_key=f"{base}:{_clean_key(qualified)}.{_clean_key(c['name'])}",
                        name=f"{t['name']}.{c['name']}",
                        definition=c["comment"] or f"Column {c['name']} of {qualified} ({', '.join(flags)}).",
                        attributes=attrs,
                        **common,  # type: ignore[arg-type]
                    ),
                    excerpt=f"{qualified}.{c['name']} {', '.join(flags)}",
                )
            )
    return drafts


def run_discovery(
    conn: Connection,
    ctx: RequestContext,
    secrets: SecretStore,
    store: ObjectStore,
    source_id: UUID,
) -> dict[str, Any]:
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
    run_id: UUID = conn.execute(
        text(
            "INSERT INTO discovery_run (tenant_id, source_id, skill, status, requested_by, started_at) "
            "VALUES (:t, :s, 'sql_schema_introspection', 'RUNNING', :by, now()) RETURNING run_id"
        ),
        {"t": src.tenant_id, "s": source_id, "by": ctx.principal.principal_id},
    ).scalar_one()
    try:
        snapshot = introspect(
            secrets.get(src.connection_ref),
            list(config.get("schemas") or []),
            bool(config.get("include_views", True)),
            int(config.get("max_tables", 500)),
        )
    except (SQLAlchemyError, OSError, RuntimeError) as exc:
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

    snapshot["captured_at"] = datetime.now(UTC).isoformat()
    key, sha = store.put(json.dumps(snapshot, sort_keys=True).encode(), ".json")
    previous = conn.execute(
        text(
            "SELECT snapshot_id FROM snapshot WHERE source_id = :s ORDER BY "
            "(SELECT started_at FROM discovery_run r WHERE r.run_id = snapshot.run_id) DESC LIMIT 1"
        ),
        {"s": source_id},
    ).scalar()
    conn.execute(
        text(
            "INSERT INTO snapshot (tenant_id, run_id, source_id, object_key, sha256, previous_snapshot_id, "
            "diff_summary) VALUES (:t, :r, :s, :k, :h, :p, CAST(:d AS jsonb))"
        ),
        {
            "t": src.tenant_id,
            "r": run_id,
            "s": source_id,
            "k": key,
            "h": sha,
            "p": previous,
            "d": json.dumps({"tables": len(snapshot["tables"])}),
        },
    )
    superseded = conn.execute(
        text(
            "UPDATE capture_draft SET status = 'DISCARDED', note = 'Superseded by a newer discovery run', "
            "updated_at = now() WHERE status = 'PENDING' AND batch_ref LIKE :prefix"
        ),
        {"prefix": f"discovery:{source_id}:%"},
    ).rowcount
    all_drafts = _drafts_for(snapshot, src.name, src.environment_id)
    new = [d for d in all_drafts if not matches_current(conn, src.tenant_id, d.content)]
    if new:
        create_drafts(conn, ctx, new, source="DISCOVERY", batch_ref=f"discovery:{source_id}:{run_id}")
    stats = {
        "tables": len(snapshot["tables"]),
        "columns": sum(len(t["columns"]) for t in snapshot["tables"]),
        "proposed": len(new),
        "unchanged": len(all_drafts) - len(new),
        "superseded_drafts": superseded,
        "truncated": snapshot["truncated"],
    }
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
    return {"run_id": run_id, "status": "SUCCEEDED", "batch_ref": f"discovery:{source_id}:{run_id}", **stats}
