"""Transact (T24/TAFJ) discovery: learn how a client's installation stores its applications and fields.

A run reads the Transact dictionary (STANDARD.SELECTION) and the TAFJ views for the chosen applications
(or a core set) through :mod:`gnosis.adapters.t24_tafj`: metadata only, read-only, never data rows. It
proposes inbox drafts, OBSERVED facts with basis SOURCE_METADATA:

* ``t24_application`` ``t24:<APP>`` and core (SYS) ``t24_field`` ``t24:<APP>><FIELD>``: PRODUCT scope, owned
  by the client (not shared). They are derived from the client's licensed Transact installation and stay with
  that client until the Temenos licence clears cross-client reuse;
* user-defined fields (USR, local references): SITE scope on the source's environment.

Without a list of applications, a run covers the core set: every application of product EB in PGM.FILE.
The record format (JSON or XML) is the source's ``record_format`` setting; when unset it is JSON for
environments on R26 or later and XML otherwise. A catalogue type that disagrees is reported as a warning.

Every draft carries evidence under the "Temenos Transact metadata (client-licensed)" licence, so the
distribution policy can tell where it came from. Re-runs skip items identical to current knowledge and close
pending drafts of earlier runs for the same application only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from gnosis.adapters import t24_tafj
from gnosis.capture.drafts import CaptureError, DraftContent, NewDraft, create_drafts, matches_current
from gnosis.context import RequestContext
from gnosis.discovery import runs
from gnosis.knowledge.lifecycle import Basis
from gnosis.storage import ObjectStore, SecretStore

TEMENOS_LICENCE = UUID("0c6b1a3e-1d2f-4c5b-9a8e-000000000005")
MAX_APPLICATIONS = 200
MAX_RECORD_CHARS = t24_tafj.MAX_RECORD_BYTES
# Transact releases from R26 on store records as JSON by default; earlier releases as XML.
JSON_FROM_RELEASE = 26
CLASS_LABEL = {"SYS": "standard", "USR": "user-defined"}
TYPE_LABEL = {"D": "data", "I": "I-descriptor", "J": "J-descriptor", "C": "constant", "P": "phrase"}


def normalise_applications(apps: list[str] | tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for a in apps:
        name = a.strip().upper()
        if not name:
            continue
        if len(name) > 100 or not all(c.isalnum() or c in "._" for c in name):
            raise ValueError(f"not a Transact application name: {a!r}")
        if name not in out:
            out.append(name)
    return out


def application_key(app: str) -> str:
    return f"t24:{app}"


def field_key(app: str, field: str) -> str:
    return f"t24:{app}>{field}"


def batch_prefix(source_id: UUID, app: str) -> str:
    return f"discovery:{source_id}:t24:{app}:"


def _product_of(conn: Connection, environment_id: UUID) -> UUID | None:
    found: UUID | None = conn.execute(
        text(
            "SELECT i.product_id FROM environment e JOIN system_instance i ON i.instance_id = e.instance_id "
            "WHERE e.environment_id = :e"
        ),
        {"e": environment_id},
    ).scalar()
    return found


def _field_definition(app: str, f: dict[str, Any]) -> str:
    kind = f"{CLASS_LABEL[f['field_class']]} {TYPE_LABEL.get(f['sys_type'], f['sys_type'])} field"
    values = {"SINGLE": "single value", "MULTI": "multi-value", "SUB": "sub-valued"}[f["multiplicity"]]
    where = f"field {f['field_no']}" if f["field_no"] else "no field number"
    if f.get("local_ref_position"):
        where = f"local reference {f['local_ref_position']}"
    text_ = f"{f['name']} of {app}: {kind}, {values}, {where}."
    if f.get("json_path"):
        text_ += f" Stored at {f['json_path']}."
    if f.get("view_column"):
        text_ += f" View column {f['view_column']}."
    return text_


def drafts_for(
    app: dict[str, Any], environment_id: UUID, product_id: UUID | None
) -> list[tuple[NewDraft, dict[str, Any]]]:
    """Drafts (with their evidence locator) for one described application."""
    name = app["application"]
    common: dict[str, Any] = {
        "status": "OBSERVED",
        "verification_basis": Basis.SOURCE_METADATA,
        "domain_codes": ["DATA"],
        "confidence": 1.0,
    }
    client_product: dict[str, Any] = {"scope": "PRODUCT", "shared": False, "product_id": product_id}
    out: list[tuple[NewDraft, dict[str, Any]]] = []
    tables = ", ".join(app["tables"]) or "no table found"
    out.append(
        (
            NewDraft(
                content=DraftContent.model_validate(
                    {
                        "kind": "t24_application",
                        "canonical_key": application_key(name),
                        "name": name,
                        "definition": f"Transact application {name} with {len(app['fields'])} fields; "
                        f"tables: {tables}.",
                        "attributes": {
                            "tables": app["tables"],
                            "company_mnemonics": app["company_mnemonics"],
                            "storage": app["storage"],
                            "view": app["view"],
                            "field_count": len(app["fields"]),
                            "mismatch_count": len(app["mismatches"]),
                        },
                        **client_product,
                        **common,
                    }
                ),
                excerpt=f"STANDARD.SELECTION {name}; view {app['view'] or '-'}",
            ),
            {"application": name},
        )
    )
    for f in app["fields"]:
        attrs = {k: v for k, v in f.items() if k != "name"}
        target: dict[str, Any] = (
            client_product
            if f["field_class"] == "SYS"
            else {"scope": "SITE", "environment_id": environment_id}
        )
        out.append(
            (
                NewDraft(
                    content=DraftContent.model_validate(
                        {
                            "kind": "t24_field",
                            "canonical_key": field_key(name, f["name"]),
                            "name": f"{name}>{f['name']}",
                            "definition": _field_definition(name, f),
                            "attributes": attrs,
                            **target,
                            **common,
                        }
                    ),
                    excerpt=f"{name} {f['field_class']} {f['name']} {f['field_no']}",
                ),
                {"application": name, "field": f["name"], "field_no": f["field_no"]},
            )
        )
    return out


def _artifact(
    conn: Connection, ctx: RequestContext, src: Any, *, key: str, sha: bytes, apps: list[str]
) -> UUID:
    artifact_id: UUID = conn.execute(
        text(
            "INSERT INTO source_artifact (tenant_id, scope, artifact_type, title, environment_id, "
            "object_key, sha256, mime_type, licence_id, classification, ingest_status, uploaded_by) "
            "VALUES (:t, 'SITE', 'DISCOVERY_SNAPSHOT', :title, :e, :k, :sha, 'application/json', :lic, "
            "'CONFIDENTIAL', 'EXTRACTED', :by) RETURNING artifact_id"
        ),
        {
            "t": src.tenant_id,
            "title": f"Transact metadata of {src.name}: {', '.join(apps)}"[:300],
            "e": src.environment_id,
            "k": key,
            "sha": sha,
            "lic": TEMENOS_LICENCE,
            "by": ctx.principal.principal_id,
        },
    ).scalar_one()
    return artifact_id


def add_evidence(
    conn: Connection, tenant_id: UUID | None, artifact_id: UUID, locator: dict[str, Any], excerpt: str
) -> UUID:
    evidence_id: UUID = conn.execute(
        text(
            "INSERT INTO evidence (tenant_id, artifact_id, locator, excerpt_sha256, extracted_by) "
            "VALUES (:t, :a, CAST(:loc AS jsonb), :h, 't24_tafj') RETURNING evidence_id"
        ),
        {
            "t": tenant_id,
            "a": artifact_id,
            "loc": json.dumps(locator, sort_keys=True),
            "h": hashlib.sha256(excerpt.encode()).digest(),
        },
    ).scalar_one()
    return evidence_id


def run(
    conn: Connection,
    ctx: RequestContext,
    secrets: SecretStore,
    store: ObjectStore,
    src: Any,
    *,
    config: dict[str, Any],
    applications: list[str] | None = None,
) -> dict[str, Any]:
    """Targeted Transact discovery for ``applications`` (default: the source's list, else the EB core set)."""
    try:
        apps = normalise_applications(applications or config.get("applications") or [])
    except ValueError as exc:
        raise CaptureError("INVALID_APPLICATION", str(exc)) from exc
    if len(apps) > MAX_APPLICATIONS:
        raise CaptureError("INVALID_APPLICATION", f"choose at most {MAX_APPLICATIONS} applications")
    record_format = record_format_for(conn, config, src.environment_id)
    run_id = runs.start_run(conn, ctx, src, "t24_tafj_metadata")
    try:
        snap = t24_tafj.snapshot(
            secrets.get(src.connection_ref),
            str(config.get("t24_schema", "public")),
            apps or None,
            record_format,
            int(config.get("core_set_limit") or t24_tafj.DEFAULT_CORE_LIMIT),
        )
    except (SQLAlchemyError, OSError, RuntimeError, ValueError) as exc:  # AdapterError is a ValueError
        return runs.fail_run(conn, ctx, src, run_id, exc)

    key, sha = runs.store_snapshot(
        conn,
        store,
        src,
        run_id,
        snapshot=snap,
        summary={"applications": [a["application"] for a in snap["applications"]]},
    )
    names = [a["application"] for a in snap["applications"]]
    artifact_id = _artifact(
        conn, ctx, src, key=key, sha=sha, apps=names if len(names) <= 10 else ["core set"]
    )
    product_id = _product_of(conn, src.environment_id)
    stats: dict[str, Any] = {
        "applications": len(snap["applications"]),
        "not_found": snap["not_found"],
        "core_set": snap["core_set"],
        "core_total": snap["core_total"],
        "core_truncated": snap["core_truncated"],
        "record_format": record_format,
        "warnings": snap["warnings"],
        "fields": 0,
        "mismatches": 0,
        "proposed": 0,
        "unchanged": 0,
        "superseded_drafts": 0,
    }
    batch_refs: list[str] = []
    for app in snap["applications"]:
        name = app["application"]
        stats["fields"] += len(app["fields"])
        stats["mismatches"] += len(app["mismatches"])
        stats["superseded_drafts"] += runs.supersede(conn, batch_prefix(src.source_id, name))
        candidates = drafts_for(app, src.environment_id, product_id)
        new = [(d, loc) for d, loc in candidates if not matches_current(conn, src.tenant_id, d.content)]
        stats["proposed"] += len(new)
        stats["unchanged"] += len(candidates) - len(new)
        if not new:
            continue
        evidence: list[UUID | None] = [
            add_evidence(conn, src.tenant_id, artifact_id, loc, d.excerpt or d.content.name) for d, loc in new
        ]
        batch_ref = f"{batch_prefix(src.source_id, name)}{run_id}"
        create_drafts(
            conn,
            ctx,
            [d for d, _ in new],
            source="DISCOVERY",
            batch_ref=batch_ref,
            artifact_id=artifact_id,
            evidence_ids=evidence,
        )
        batch_refs.append(batch_ref)
    runs.finish_run(conn, ctx, src, run_id, stats)
    return {
        "run_id": run_id,
        "status": "SUCCEEDED",
        "adapter": "t24_tafj",
        "batch_ref": batch_refs[0] if len(batch_refs) == 1 else None,
        "batch_refs": batch_refs,
        "snapshot": {a["application"]: {"mismatches": a["mismatches"]} for a in snap["applications"]},
        **stats,
    }


# ----------------------------------------------------------------------------------------------- live browse
def record_format_for(conn: Connection, config: dict[str, Any], environment_id: UUID) -> t24_tafj.Storage:
    """The configured record format; when unset, JSON from release R26 on and XML before (or unknown)."""
    configured = config.get("record_format")
    if configured in {"JSON", "XML"}:
        return "JSON" if configured == "JSON" else "XML"
    ordinal = conn.execute(
        text(
            "SELECT r.ordinal FROM environment e JOIN product_release r ON r.release_id = e.release_id "
            "WHERE e.environment_id = :e"
        ),
        {"e": environment_id},
    ).scalar()
    return "JSON" if ordinal is not None and ordinal >= JSON_FROM_RELEASE else "XML"


@dataclass(frozen=True)
class Access:
    url: str
    schema: str
    record_format: t24_tafj.Storage


def source_access(conn: Connection, secrets: SecretStore, source_id: UUID) -> Access:
    """Connection, schema and record format of an approved Transact source (read through RLS)."""
    row = conn.execute(
        text(
            "SELECT connection_ref, config, status, environment_id FROM source_system WHERE source_id = :id"
        ),
        {"id": source_id},
    ).first()
    if row is None:
        raise CaptureError("NOT_FOUND", "source not found")
    config = row.config if isinstance(row.config, dict) else json.loads(row.config)
    if config.get("adapter") != "t24_tafj":
        raise CaptureError("NOT_T24_SOURCE", "this source is not a Transact (TAFJ) database")
    if row.status != "APPROVED":
        raise CaptureError("SOURCE_NOT_APPROVED", f"source is {row.status}")
    return Access(
        secrets.get(row.connection_ref),
        str(config.get("t24_schema", "public")),
        record_format_for(conn, config, row.environment_id),
    )


def _live(fn: Any) -> Any:
    try:
        return fn()
    except t24_tafj.AdapterError as exc:
        raise CaptureError(exc.code, str(exc).removeprefix(f"{exc.code}: ")) from exc
    except (ValueError, RecursionError) as exc:  # malformed dictionary content: never a server error
        raise CaptureError("RECORD_INVALID", str(exc)[:300] or type(exc).__name__) from exc
    except (SQLAlchemyError, OSError) as exc:
        message = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
        raise CaptureError("SOURCE_UNAVAILABLE", message) from exc


def search_applications(access: Access, query: str, limit: int = 50) -> list[str]:
    def go() -> list[str]:
        with t24_tafj.read_only(access.url) as conn:
            return t24_tafj.search_applications(conn, t24_tafj.probe(conn, access.schema), query, limit)

    result: list[str] = _live(go)
    return result


def describe_application(access: Access, application: str) -> dict[str, Any]:
    """Live view of one application (fields, mismatches); nothing is stored."""
    app = normalise_applications([application])[0]

    def go() -> dict[str, Any] | None:
        with t24_tafj.read_only(access.url) as conn:
            p = t24_tafj.probe(conn, access.schema)
            record = t24_tafj.read_ss(conn, p, [app]).get(app)
            if record is None:
                return None
            found = t24_tafj.describe_application(conn, p, app, record, access.record_format)
            return {**found, "warnings": t24_tafj.format_warnings(p, access.record_format)}

    found: dict[str, Any] | None = _live(go)
    if found is None:
        raise CaptureError("NOT_FOUND", f"application {app} is not in STANDARD.SELECTION")
    return found


def decode(record: Any, fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Decode a pasted record with the given field definitions. Pure: nothing is stored."""
    defs = [t24_tafj.T24Field(**f) for f in fields or []]
    result: dict[str, Any] = _live(lambda: t24_tafj.decode_record(record, defs))
    return result
