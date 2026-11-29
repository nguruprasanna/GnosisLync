"""Knowledge packages: immutable, versioned snapshots of VERIFIED knowledge (docs/architecture/01 DR-07).

Consumers (RIS Sense, EKWORLD) read a *published package version*, never the working copy. This module is a
deterministic service (doc 04 §1): no LLM, fully reproducible.

* A package is defined once by scope and anchor (SITE → one environment, PRODUCT → one product, GENERIC,
  SVARM_INTERNAL) and never changes identity (DB trigger).
* **Build** snapshots the current VERIFIED head of every entity in the package, writes the members once, and
  computes the SemVer bump against the latest published version (doc 02 §6): MAJOR when an entity is removed
  or a FINANCIAL change lands, MINOR for additions and SEMANTIC changes, PATCH for descriptive edits.
  Deterministic validations run; the version ends ``VALIDATING`` (publishable) or ``VALIDATION_FAILED``.
  Building again replaces an unpublished build (``DISCARDED``); identical content returns the existing build.
* **Publish** is human-only, re-checks that the snapshot still equals the verified knowledge
  (``PACKAGE_STALE`` otherwise) and records who published it with the manifest hash.
* **Withdraw** marks a published version ``WITHDRAWN``; consumers fall back to the previous published
  version (doc 11 §5: rollback without destructive updates).
* Defining, building, publishing and withdrawing need a role whose ``package_authority`` covers the
  package scope; every step writes an audit event in the same transaction. Version numbers are never reused.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.context import PrincipalKind, RequestContext
from gnosis.knowledge.registry import KnowledgeError, Scope
from gnosis.roles import RoleRegistry

Level = Literal["MAJOR", "MINOR", "PATCH"]
LEVEL_ORDER: dict[str, int] = {"PATCH": 0, "MINOR": 1, "MAJOR": 2}
MATERIALITY_LEVEL: dict[str, Level] = {
    "FINANCIAL": "MAJOR",
    "SEMANTIC": "MINOR",
    "DESCRIPTIVE": "PATCH",
    "COSMETIC": "PATCH",
}
MANIFEST_FORMAT = "gnosis.package/1"
REGRESSION_NOTE = "knowledge regression engine arrives in Phase 3 (docs/architecture/09 §6); not run"


class PackageError(KnowledgeError):
    pass


# ----------------------------------------------------------------------------------------------- semver
@dataclass(frozen=True, order=True)
class SemVer:
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, value: str) -> SemVer:
        parts = value.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            raise ValueError(f"not a semantic version: {value!r}")
        return cls(int(parts[0]), int(parts[1]), int(parts[2]))

    def bump(self, level: Level) -> SemVer:
        if level == "MAJOR":
            return SemVer(self.major + 1, 0, 0)
        if level == "MINOR":
            return SemVer(self.major, self.minor + 1, 0)
        return SemVer(self.major, self.minor, self.patch + 1)

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def next_semver(published: SemVer | None, highest: SemVer | None, level: Level) -> SemVer:
    """Bump the latest published version; numbers only increase and are never reused, even after failures."""
    candidate = (published or SemVer(0, 0, 0)).bump(level)
    if highest is not None and candidate <= highest:
        candidate = highest.bump(level)
    return candidate


# ----------------------------------------------------------------------------------------------- members
@dataclass(frozen=True)
class Member:
    entity_id: UUID
    kind: str
    canonical_key: str
    version_id: UUID
    version_no: int
    content_hash: bytes
    financial_significance: str
    release_from: int | None
    release_to: int | None

    def ref(self) -> dict[str, Any]:
        return {
            "entity_id": str(self.entity_id),
            "kind": self.kind,
            "canonical_key": self.canonical_key,
            "version_no": self.version_no,
        }


def diff_members(
    old: Mapping[UUID, Member], new: Mapping[UUID, Member], materiality: Mapping[UUID, str | None]
) -> dict[str, Any]:
    """Classify the change from ``old`` to ``new``; ``level`` is None when nothing changed.

    ``materiality`` maps a changed entity to the highest change-item materiality between the two versions, or
    None when unknown (then FINANCIAL-significant knowledge is treated as MAJOR, anything else as MINOR).
    """
    added = [new[e] for e in sorted(new.keys() - old.keys())]
    removed = [old[e] for e in sorted(old.keys() - new.keys())]
    changed = [e for e in sorted(new.keys() & old.keys()) if new[e].version_id != old[e].version_id]
    levels: list[Level] = []
    if removed:
        levels.append("MAJOR")
    if added:
        levels.append("MINOR")
    changed_out = []
    for e in changed:
        m = materiality.get(e)
        if m is None:
            levels.append("MAJOR" if new[e].financial_significance != "NONE" else "MINOR")
        else:
            levels.append(MATERIALITY_LEVEL[m])
        changed_out.append(
            {
                **new[e].ref(),
                "from_version_no": old[e].version_no,
                "to_version_no": new[e].version_no,
                "materiality": m,
            }
        )
    return {
        "level": max(levels, key=LEVEL_ORDER.__getitem__) if levels else None,
        "added": [m.ref() for m in added],
        "removed": [m.ref() for m in removed],
        "changed": changed_out,
    }


# ----------------------------------------------------------------------------------------------- inputs
class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackageDefinition(_Input):
    code: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
    title: str | None = Field(default=None, max_length=300)
    scope: Scope
    target: Literal["TENANT", "SHARED"]
    environment_id: UUID | None = None
    product_id: UUID | None = None

    @model_validator(mode="after")
    def _anchors(self) -> PackageDefinition:
        if self.scope == "SITE":
            if self.environment_id is None or self.target != "TENANT" or self.product_id is not None:
                raise ValueError("a SITE package needs environment_id, target TENANT and no product_id")
        elif self.environment_id is not None:
            raise ValueError("only SITE packages are anchored to an environment")
        if self.scope == "PRODUCT" and self.product_id is None:
            raise ValueError("a PRODUCT package needs product_id")
        if self.scope in {"GENERIC", "SVARM_INTERNAL"} and (self.target != "SHARED" or self.product_id):
            raise ValueError(f"a {self.scope} package is shared (target SHARED) and has no product_id")
        return self


@dataclass(frozen=True)
class _Package:
    package_id: UUID
    tenant_id: UUID | None
    scope: str
    code: str
    environment_id: UUID | None
    product_id: UUID | None


@dataclass(frozen=True)
class _Version:
    package_version_id: UUID
    semver: SemVer
    status: str


# ----------------------------------------------------------------------------------------------- authority
def _authorise(ctx: RequestContext, role: str, roles: RoleRegistry, scope: str, *, human: bool) -> None:
    principal = ctx.principal
    if human and principal.kind is not PrincipalKind.HUMAN:
        raise PackageError("HUMAN_PUBLICATION_REQUIRED", "only human principals publish or withdraw packages")
    if role not in principal.roles:
        raise PackageError("ROLE_NOT_GRANTED", f"principal does not hold role {role!r}")
    profile = roles.get(role)
    if profile is None or scope not in profile.package_authority.scopes:
        raise PackageError("PACKAGE_AUTHORITY_INSUFFICIENT", f"role {role!r} cannot manage {scope} packages")


def _target_tenant(ctx: RequestContext, target: str) -> UUID | None:
    if target == "SHARED":
        if not ctx.can_write_shared:
            raise PackageError("SHARED_WRITE_FORBIDDEN", "principal may not manage shared packages")
        return None
    if len(ctx.tenant_ids) != 1:
        raise PackageError("TENANT_REQUIRED", "X-Gnosis-Tenant must select exactly one tenant")
    return next(iter(ctx.tenant_ids))


# ----------------------------------------------------------------------------------------------- define
def create_package(
    conn: Connection, ctx: RequestContext, d: PackageDefinition, *, role: str, roles: RoleRegistry
) -> UUID:
    _authorise(ctx, role, roles, d.scope, human=False)
    tenant_id = _target_tenant(ctx, d.target)
    if d.environment_id is not None:
        env_tenant = conn.execute(
            text("SELECT tenant_id FROM environment WHERE environment_id = :e AND valid_to IS NULL"),
            {"e": d.environment_id},
        ).scalar_one_or_none()
        if env_tenant is None:  # RLS: another tenant's environment is invisible
            raise PackageError("NOT_FOUND", f"environment {d.environment_id} not found")
        if env_tenant != tenant_id:
            raise PackageError("SCOPE_TARGET_MISMATCH", "the environment belongs to another tenant")
    if (
        d.product_id is not None
        and conn.execute(text("SELECT 1 FROM product WHERE product_id = :p"), {"p": d.product_id}).first()
        is None
    ):
        raise PackageError("NOT_FOUND", f"product {d.product_id} not found")
    if conn.execute(
        text("SELECT 1 FROM knowledge_package WHERE tenant_id IS NOT DISTINCT FROM :t AND code = :c"),
        {"t": tenant_id, "c": d.code},
    ).first():
        raise PackageError("PACKAGE_EXISTS", f"package {d.code!r} already exists")
    package_id: UUID = conn.execute(
        text(
            "INSERT INTO knowledge_package (tenant_id, scope, environment_id, product_id, code, title, "
            "created_by) VALUES (:t, :s, :e, :p, :c, :title, :by) RETURNING package_id"
        ),
        {
            "t": tenant_id,
            "s": d.scope,
            "e": d.environment_id,
            "p": d.product_id,
            "c": d.code,
            "title": d.title,
            "by": ctx.principal.principal_id,
        },
    ).scalar_one()
    audit.record(
        conn,
        ctx,
        "package.create",
        tenant_id=tenant_id,
        role=role,
        object_ref=f"package:{package_id}",
        details={"code": d.code, "scope": d.scope},
    )
    return package_id


_PACKAGE_COLUMNS = "package_id, tenant_id, scope, code, environment_id, product_id"
_LOAD_PACKAGE = f"SELECT {_PACKAGE_COLUMNS} FROM knowledge_package WHERE package_id = :p"  # noqa: S608
_LOCK_PACKAGE = _LOAD_PACKAGE + " FOR UPDATE"


def _lock_package(conn: Connection, package_id: UUID) -> _Package:
    row = conn.execute(text(_LOCK_PACKAGE), {"p": package_id}).first()
    if row is None:
        # FOR UPDATE needs the UPDATE policy: shared packages are visible, not lockable, without shared write.
        if conn.execute(text(_LOAD_PACKAGE), {"p": package_id}).first() is not None:
            raise PackageError("SHARED_WRITE_FORBIDDEN", "principal may not manage shared packages")
        raise PackageError("NOT_FOUND", f"package {package_id} not found")
    return _Package(*row)


# ----------------------------------------------------------------------------------------------- build
_MEMBER_COLUMNS = """e.entity_id, e.kind, e.canonical_key, v.version_id, v.version_no, v.content_hash,
                     v.financial_significance, v.release_from, v.release_to"""
_SELECT_CURRENT = f"""SELECT {_MEMBER_COLUMNS}
    FROM knowledge_entity e
    JOIN entity_head h ON h.entity_id = e.entity_id
    JOIN entity_version v ON v.version_id = h.verified_version
    WHERE e.scope = :scope AND e.tenant_id IS NOT DISTINCT FROM :t AND e.merged_into IS NULL
      AND (CAST(:env AS uuid) IS NULL OR e.environment_id = :env)
      AND (CAST(:prod AS uuid) IS NULL OR e.product_id = :prod)"""  # noqa: S608 - constant column list
_SELECT_BUILT = f"""SELECT {_MEMBER_COLUMNS}
    FROM package_member m
    JOIN entity_version v ON v.version_id = m.entity_version_id
    JOIN knowledge_entity e ON e.entity_id = v.entity_id
    WHERE m.package_version_id = :pv"""  # noqa: S608 - constant column list


def _members(rows: Any) -> dict[UUID, Member]:
    return {r[0]: Member(r[0], r[1], r[2], r[3], r[4], bytes(r[5]), r[6], r[7], r[8]) for r in rows}


def _current_members(conn: Connection, pkg: _Package) -> dict[UUID, Member]:
    params = {"scope": pkg.scope, "t": pkg.tenant_id, "env": pkg.environment_id, "prod": pkg.product_id}
    return _members(conn.execute(text(_SELECT_CURRENT), params))


def _built_members(conn: Connection, package_version_id: UUID) -> dict[UUID, Member]:
    return _members(conn.execute(text(_SELECT_BUILT), {"pv": package_version_id}))


def _versions(conn: Connection, package_id: UUID) -> list[_Version]:
    rows = conn.execute(
        text("SELECT package_version_id, semver, status FROM package_version WHERE package_id = :p"),
        {"p": package_id},
    )
    return [_Version(r[0], SemVer.parse(r[1]), r[2]) for r in rows]


def _latest(versions: list[_Version], status: str) -> _Version | None:
    matching = [v for v in versions if v.status == status]
    return max(matching, key=lambda v: v.semver) if matching else None


def _materiality(
    conn: Connection, old: Mapping[UUID, Member], new: Mapping[UUID, Member]
) -> dict[UUID, str | None]:
    out: dict[UUID, str | None] = {}
    for e in new.keys() & old.keys():
        lo, hi = sorted((old[e].version_no, new[e].version_no))
        if lo == hi:
            continue
        out[e] = conn.execute(
            text(
                """SELECT ci.materiality FROM change_item ci
                   JOIN entity_version v ON v.version_id = ci.entity_version_id
                   WHERE v.entity_id = :e AND v.version_no > :lo AND v.version_no <= :hi
                   ORDER BY array_position(ARRAY['COSMETIC','DESCRIPTIVE','SEMANTIC','FINANCIAL'],
                                           ci.materiality) DESC LIMIT 1"""
            ),
            {"e": e, "lo": lo, "hi": hi},
        ).scalar_one_or_none()
    return out


def _base_versions(conn: Connection, pkg: _Package) -> dict[str, str]:
    """Latest published shared packages this one builds on: GENERIC, plus PRODUCT for the same product."""
    if pkg.tenant_id is None and pkg.scope == "GENERIC":
        return {}
    product, release = pkg.product_id, None
    if pkg.environment_id is not None:
        product, release = conn.execute(
            text(
                """SELECT i.product_id, r.code FROM environment e
                   JOIN system_instance i ON i.instance_id = e.instance_id
                   JOIN product_release r ON r.release_id = e.release_id WHERE e.environment_id = :e"""
            ),
            {"e": pkg.environment_id},
        ).one()
    rows = conn.execute(
        text(
            """SELECT p.package_id, p.code, p.scope FROM knowledge_package p
               WHERE p.tenant_id IS NULL AND p.package_id <> :self
                 AND (p.scope = 'GENERIC' OR (p.scope = 'PRODUCT' AND p.product_id = :prod))"""
        ),
        {"self": pkg.package_id, "prod": product},
    ).all()
    bases: dict[str, str] = {}
    for package_id, code, scope in rows:
        latest = _latest(_versions(conn, package_id), "PUBLISHED")
        if latest is not None:
            suffix = f"@{release}" if scope == "PRODUCT" and release else ""
            bases[code] = f"{latest.semver}{suffix}"
    return bases


def _validate(conn: Connection, pkg: _Package, members: Mapping[UUID, Member]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    if pkg.environment_id is not None:
        ordinal = conn.execute(
            text(
                "SELECT r.ordinal FROM environment e JOIN product_release r ON r.release_id = e.release_id "
                "WHERE e.environment_id = :e"
            ),
            {"e": pkg.environment_id},
        ).scalar_one()
        outside = [
            m.canonical_key
            for m in members.values()
            if (m.release_from is not None and ordinal < m.release_from)
            or (m.release_to is not None and ordinal > m.release_to)
        ]
        checks.append({"check": "RELEASE_APPLICABLE", "passed": not outside, "failures": sorted(outside)})
    pending = (
        conn.execute(
            text(
                """SELECT DISTINCT e.canonical_key FROM entity_version v
               JOIN knowledge_entity e ON e.entity_id = v.entity_id
               WHERE v.entity_id = ANY(:ids) AND v.status IN ('UNDER_REVIEW','PROVISIONAL')
               ORDER BY 1"""
            ),
            {"ids": list(members)},
        )
        .scalars()
        .all()
    )
    warnings = [{"warning": "PENDING_REVIEW", "items": list(pending)}] if pending else []
    return {
        "passed": all(c["passed"] for c in checks),
        "checks": checks,
        "warnings": warnings,
        "notes": [REGRESSION_NOTE],
    }


def build_manifest(
    pkg: Mapping[str, Any], semver: str, base_versions: Mapping[str, str], members: Mapping[UUID, Member]
) -> dict[str, Any]:
    """The canonical manifest of a package version; its SHA-256 is recorded at build time."""
    return {
        "format": MANIFEST_FORMAT,
        "package": pkg["code"],
        "scope": pkg["scope"],
        "tenant_id": str(pkg["tenant_id"]) if pkg["tenant_id"] else None,
        "environment_id": str(pkg["environment_id"]) if pkg["environment_id"] else None,
        "product_id": str(pkg["product_id"]) if pkg["product_id"] else None,
        "semver": semver,
        "base_versions": dict(sorted(base_versions.items())),
        "members": [
            {**m.ref(), "version_id": str(m.version_id), "content_hash": m.content_hash.hex()}
            for m in sorted(members.values(), key=lambda m: str(m.entity_id))
        ],
    }


def manifest_sha256(manifest: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).digest()


def _same(a: Mapping[UUID, Member], b: Mapping[UUID, Member]) -> bool:
    return {e: m.version_id for e, m in a.items()} == {e: m.version_id for e, m in b.items()}


def build(conn: Connection, ctx: RequestContext, package_id: UUID, *, role: str, roles: RoleRegistry) -> str:
    """Build the next version from the current VERIFIED knowledge; returns its semver."""
    pkg = _lock_package(conn, package_id)
    _authorise(ctx, role, roles, pkg.scope, human=False)
    members = _current_members(conn, pkg)
    if not members:
        raise PackageError("EMPTY_PACKAGE", "no VERIFIED knowledge matches this package")
    versions = _versions(conn, package_id)
    in_flight = _latest(versions, "VALIDATING")
    if in_flight is not None and _same(_built_members(conn, in_flight.package_version_id), members):
        return str(in_flight.semver)  # idempotent: the pending build already holds exactly this content
    published = _latest(versions, "PUBLISHED")
    old = _built_members(conn, published.package_version_id) if published else {}
    changes = diff_members(old, members, _materiality(conn, old, members))
    against = str(published.semver) if published else None
    if changes["level"] is None:
        raise PackageError("NO_CHANGES", f"knowledge is identical to published version {against}")
    semver = str(
        next_semver(
            published.semver if published else None,
            max((v.semver for v in versions), default=None),
            changes["level"],
        )
    )
    changes["against"] = against
    for v in versions:
        if v.status == "VALIDATING":
            conn.execute(
                text("UPDATE package_version SET status = 'DISCARDED' WHERE package_version_id = :v"),
                {"v": v.package_version_id},
            )
            audit.record(
                conn,
                ctx,
                "package.discard",
                tenant_id=pkg.tenant_id,
                role=role,
                object_ref=f"package:{package_id}",
                details={"semver": str(v.semver), "replaced_by": semver},
            )
    bases = _base_versions(conn, pkg)
    validation = _validate(conn, pkg, members)
    digest = manifest_sha256(build_manifest(asdict(pkg), semver, bases, members))
    pv_id: UUID = conn.execute(
        text(
            """INSERT INTO package_version (package_id, tenant_id, semver, base_versions, status, built_by,
                   changes, validation, manifest_sha256)
               VALUES (:p, :t, :s, CAST(:b AS jsonb), 'BUILDING', :by, CAST(:c AS jsonb), CAST(:val AS jsonb),
                       :h)
               RETURNING package_version_id"""
        ),
        {
            "p": package_id,
            "t": pkg.tenant_id,
            "s": semver,
            "b": json.dumps(bases),
            "by": ctx.principal.principal_id,
            "c": json.dumps(changes),
            "val": json.dumps(validation),
            "h": digest,
        },
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO package_member (package_version_id, tenant_id, entity_version_id) "
            "VALUES (:pv, :t, :v)"
        ),
        [{"pv": pv_id, "t": pkg.tenant_id, "v": m.version_id} for m in members.values()],
    )
    status = "VALIDATING" if validation["passed"] else "VALIDATION_FAILED"
    conn.execute(
        text("UPDATE package_version SET status = :s WHERE package_version_id = :v"),
        {"s": status, "v": pv_id},
    )
    audit.record(
        conn,
        ctx,
        "package.build",
        tenant_id=pkg.tenant_id,
        role=role,
        object_ref=f"package:{package_id}",
        details={
            "semver": semver,
            "status": status,
            "level": changes["level"],
            "members": len(members),
            "manifest_sha256": digest.hex(),
        },
    )
    return semver


# ----------------------------------------------------------------------------------------------- publish
def _version(conn: Connection, package_id: UUID, semver: str) -> _Version:
    row = conn.execute(
        text(
            "SELECT package_version_id, semver, status FROM package_version "
            "WHERE package_id = :p AND semver = :s"
        ),
        {"p": package_id, "s": semver},
    ).first()
    if row is None:
        raise PackageError("NOT_FOUND", f"package version {semver} not found")
    return _Version(row[0], SemVer.parse(row[1]), row[2])


def publish(
    conn: Connection, ctx: RequestContext, package_id: UUID, semver: str, *, role: str, roles: RoleRegistry
) -> None:
    pkg = _lock_package(conn, package_id)
    _authorise(ctx, role, roles, pkg.scope, human=True)
    v = _version(conn, package_id, semver)
    if v.status != "VALIDATING":
        raise PackageError("VERSION_NOT_PUBLISHABLE", f"version {semver} is {v.status}")
    if not _same(_built_members(conn, v.package_version_id), _current_members(conn, pkg)):
        raise PackageError("PACKAGE_STALE", "verified knowledge changed since this build; build again")
    conn.execute(
        text(
            "UPDATE package_version SET status = 'PUBLISHED', published_by = :by, published_at = now() "
            "WHERE package_version_id = :v"
        ),
        {"by": ctx.principal.principal_id, "v": v.package_version_id},
    )
    audit.record(
        conn,
        ctx,
        "package.publish",
        tenant_id=pkg.tenant_id,
        role=role,
        object_ref=f"package:{package_id}",
        details={"semver": semver, "package_version_id": str(v.package_version_id)},
    )


def withdraw(
    conn: Connection,
    ctx: RequestContext,
    package_id: UUID,
    semver: str,
    *,
    reason: str,
    role: str,
    roles: RoleRegistry,
) -> str | None:
    """Withdraw a published version; returns the version consumers now fall back to (or None)."""
    pkg = _lock_package(conn, package_id)
    _authorise(ctx, role, roles, pkg.scope, human=True)
    v = _version(conn, package_id, semver)
    if v.status != "PUBLISHED":
        raise PackageError("VERSION_NOT_PUBLISHED", f"version {semver} is {v.status}")
    conn.execute(
        text(
            "UPDATE package_version SET status = 'WITHDRAWN', withdrawn_by = :by, withdrawn_at = now(), "
            "withdrawn_reason = :why WHERE package_version_id = :v"
        ),
        {"by": ctx.principal.principal_id, "why": reason, "v": v.package_version_id},
    )
    fallback = latest_published(conn, package_id)
    audit.record(
        conn,
        ctx,
        "package.withdraw",
        tenant_id=pkg.tenant_id,
        role=role,
        object_ref=f"package:{package_id}",
        details={"semver": semver, "reason": reason, "now_serving": fallback},
    )
    return fallback


# ----------------------------------------------------------------------------------------------- read
def latest_published(conn: Connection, package_id: UUID) -> str | None:
    latest = _latest(_versions(conn, package_id), "PUBLISHED")
    return str(latest.semver) if latest else None


_PACKAGE_READ = f"SELECT {_PACKAGE_COLUMNS}, title, created_by, created_at FROM knowledge_package"  # noqa: S608


def list_packages(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(text(_PACKAGE_READ + " ORDER BY scope, code")).mappings().all()
    return [{**dict(r), "latest_published": latest_published(conn, r["package_id"])} for r in rows]


def get_package(conn: Connection, package_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(text(_PACKAGE_READ + " WHERE package_id = :p"), {"p": package_id}).mappings().first()
    if row is None:
        return None
    versions = (
        conn.execute(
            text(
                """SELECT v.package_version_id, v.semver, v.status, v.built_by, v.built_at, v.published_by,
                      v.published_at, v.withdrawn_at, v.changes->>'level' AS level,
                      (SELECT count(*) FROM package_member m
                        WHERE m.package_version_id = v.package_version_id) AS member_count
               FROM package_version v WHERE v.package_id = :p"""
            ),
            {"p": package_id},
        )
        .mappings()
        .all()
    )
    ordered = sorted((dict(v) for v in versions), key=lambda v: SemVer.parse(v["semver"]), reverse=True)
    return {**dict(row), "latest_published": latest_published(conn, package_id), "versions": ordered}


def get_version(conn: Connection, package_id: UUID, semver: str) -> dict[str, Any] | None:
    row = (
        conn.execute(
            text(
                """SELECT package_version_id, semver, status, base_versions, changes, validation, built_by,
                      built_at, published_by, published_at, withdrawn_by, withdrawn_at, withdrawn_reason,
                      manifest_sha256
               FROM package_version WHERE package_id = :p AND semver = :s"""
            ),
            {"p": package_id, "s": semver},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    out = dict(row)
    out["manifest_sha256"] = bytes(row["manifest_sha256"]).hex() if row["manifest_sha256"] else None
    members = _built_members(conn, row["package_version_id"])
    out["members"] = [
        {**m.ref(), "version_id": str(m.version_id), "financial_significance": m.financial_significance}
        for m in sorted(members.values(), key=lambda m: m.canonical_key)
    ]
    return out


def get_manifest(conn: Connection, package_id: UUID, semver: str) -> dict[str, Any] | None:
    """The canonical manifest rebuilt from the immutable rows, and whether it still matches its hash."""
    pkg = conn.execute(text(_PACKAGE_READ + " WHERE package_id = :p"), {"p": package_id}).mappings().first()
    row = conn.execute(
        text(
            "SELECT package_version_id, base_versions, manifest_sha256 FROM package_version "
            "WHERE package_id = :p AND semver = :s"
        ),
        {"p": package_id, "s": semver},
    ).first()
    if pkg is None or row is None:
        return None
    manifest = build_manifest(dict(pkg), semver, row[1], _built_members(conn, row[0]))
    recorded = bytes(row[2]).hex() if row[2] else None
    digest = manifest_sha256(manifest).hex()
    return {"manifest": manifest, "sha256": digest, "recorded_sha256": recorded, "intact": digest == recorded}


def shared_package_by_code(conn: Connection, code: str) -> UUID | None:
    """The shared (all-clients) package with this code, if visible."""
    found: UUID | None = conn.execute(
        text("SELECT package_id FROM knowledge_package WHERE code = :c AND tenant_id IS NULL"), {"c": code}
    ).scalar()
    return found


def bundle_members(conn: Connection, package_version_id: UUID) -> list[dict[str, Any]]:
    """The full content of every member of a built version (what a distribution bundle carries)."""
    rows = conn.execute(
        text(
            """SELECT e.entity_id, v.version_id, v.version_no, e.scope, e.kind, e.canonical_key,
                      e.domain_codes, v.name, v.definition, v.attributes, v.epistemic_class,
                      v.financial_significance, v.confidence, v.sensitivity, v.release_from, v.release_to
               FROM package_member m
               JOIN entity_version v ON v.version_id = m.entity_version_id
               JOIN knowledge_entity e ON e.entity_id = v.entity_id
               WHERE m.package_version_id = :pv ORDER BY e.entity_id"""
        ),
        {"pv": package_version_id},
    ).mappings()
    return [
        {
            **dict(r),
            "entity_id": str(r["entity_id"]),
            "version_id": str(r["version_id"]),
            "domain_codes": sorted(r["domain_codes"]),
            "financial_significance": str(r["financial_significance"]),
            "confidence": float(r["confidence"]) if r["confidence"] is not None else None,
        }
        for r in rows
    ]
