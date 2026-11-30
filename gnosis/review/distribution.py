"""Distribution of published packages to other GnosisLync instances (clients): signed bundles.

Overlay principle: what leaves an instance is shared knowledge that may legally go to every client:
Svarm-authored meaning, rules, mappings and record formats keyed by identifiers. Each client resolves
positions from its own licensed installation.

* :func:`check_distributable` is the policy gate at export. The version must be PUBLISHED, the package shared
  (no tenant) and GENERIC or PRODUCT; every member's sensitivity must be PUBLIC or INTERNAL; every licence
  behind the evidence of *any version* of a member's entity must allow cross-client reuse and must not be
  INTERNAL_ONLY. A licence is resolved for the client the evidence comes from (its override, else the global
  licence, independent of the caller's row-level security); shared evidence uses the global licence unless it
  records the client it was derived from. Evidence on an entity merged into a member (directly or through a
  chain) counts for that member; a merged entity the caller cannot see fails closed. Transact applications and
  fields are Temenos-derived by default: without Temenos-licence evidence they need the global Temenos
  licence cleared. Other members without
  evidence count as Svarm-authored. Anything else: ``DISTRIBUTION_BLOCKED`` with the reasons.
* :func:`export_bundle` produces a ``gnosis.bundle/1`` document signed with Ed25519. Only the publisher
  (Svarm) instance holds a signing key.
* :func:`verify_bundle` checks the publisher is trusted, the key is one of its trusted keys (several are
  trusted during a key rotation, matched by key id), the signature, and that the items are exactly the
  manifest's members. Anything malformed, even when validly signed, is ``BUNDLE_INVALID``.
* Trust (:func:`effective_trust`) is the read-only starting list of ``GNOSIS_TRUSTED_PUBLISHERS`` plus the
  keys platform administrators add in the web app (``trusted_publisher``), minus every key id revoked there;
  a revocation is permanent and also overrides the environment. Only public keys are stored.
* :func:`import_bundle` records the import and creates CANDIDATE drafts (source PACKAGE) that go through the
  receiving instance's normal human review; items identical to current knowledge are skipped. A version older
  than one imported before is allowed but flagged (``downgrade`` with a warning).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import Connection, text

from gnosis import audit
from gnosis.capture.drafts import DraftContent, NewDraft, create_drafts, matches_current
from gnosis.context import RequestContext
from gnosis.licences import EffectiveLicence, effective_licence
from gnosis.review import packages
from gnosis.review.packages import PackageError, SemVer

BUNDLE_FORMAT = "gnosis.bundle/1"
DISTRIBUTABLE_SCOPES = frozenset({"GENERIC", "PRODUCT"})
DISTRIBUTABLE_SENSITIVITY = frozenset({"PUBLIC", "INTERNAL"})
TEMENOS_LICENCE = UUID("0c6b1a3e-1d2f-4c5b-9a8e-000000000005")  # Temenos Transact metadata (client-licensed)
TRANSACT_KINDS = frozenset({"t24_application", "t24_field"})


class DistributionBlocked(PackageError):
    def __init__(self, reasons: list[dict[str, Any]]) -> None:
        summary = "; ".join(
            f"{r['code']}" + (f" ({r['item']})" if r.get("item") else "") + f": {r['detail']}"
            for r in reasons
        )
        super().__init__("DISTRIBUTION_BLOCKED", summary[:2000])
        self.reasons = reasons


# ----------------------------------------------------------------------------------------------- signing
def _normalise(value: Any) -> Any:
    """Integral floats become ints, so a bundle re-serialised by JavaScript (1.0 → 1) still verifies."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalise(v) for v in value]
    return value


def canonical_json(value: Any) -> bytes:
    return json.dumps(_normalise(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def key_id(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:16]


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(value: Any, code: str, what: str) -> bytes:
    try:
        return base64.b64decode(str(value), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PackageError(code, f"{what} is not valid base64") from exc


@dataclass(frozen=True)
class Signer:
    name: str
    private_key: Ed25519PrivateKey

    @classmethod
    def from_seed(cls, name: str, seed_b64: str | None) -> Signer:
        if not seed_b64:
            raise PackageError(
                "SIGNING_NOT_CONFIGURED", "this instance has no signing key (GNOSIS_SIGNING_KEY)"
            )
        seed = _unb64(seed_b64, "SIGNING_NOT_CONFIGURED", "GNOSIS_SIGNING_KEY")
        if len(seed) != 32:
            raise PackageError("SIGNING_NOT_CONFIGURED", "GNOSIS_SIGNING_KEY must be a 32-byte Ed25519 seed")
        return cls(name, Ed25519PrivateKey.from_private_bytes(seed))

    @property
    def public_raw(self) -> bytes:
        return self.private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    @property
    def key_id(self) -> str:
        return key_id(self.public_raw)

    def describe(self) -> dict[str, str]:
        return {"publisher": self.name, "key_id": self.key_id, "public_key": _b64(self.public_raw)}


def sign(bundle: dict[str, Any], signer: Signer) -> dict[str, Any]:
    body = {k: v for k, v in bundle.items() if k != "signature"}
    return {**body, "signature": _b64(signer.private_key.sign(canonical_json(body)))}


def trusted_key_ids(trusted: Mapping[str, list[str]]) -> dict[str, list[str]]:
    return {
        name: [key_id(_unb64(k, "UNTRUSTED_PUBLISHER", "trusted key")) for k in keys]
        for name, keys in trusted.items()
    }


# ----------------------------------------------------------------------------------------------- trust
_P = 2**255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P


def _decode_point(raw: bytes) -> tuple[int, int] | None:
    """The affine (x, y) of 32 bytes in canonical RFC 8032 §5.1.3 encoding, or ``None``."""
    if len(raw) != 32:
        return None
    y = int.from_bytes(raw, "little") & ((1 << 255) - 1)
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if raw[31] >> 7 else (0, y)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != raw[31] >> 7:
        x = _P - x
    return x, y


def is_ed25519_point(raw: bytes) -> bool:
    """Whether 32 bytes decode to a point of the Ed25519 curve (RFC 8032 §5.1.3)."""
    return _decode_point(raw) is not None


def is_small_order(raw: bytes) -> bool:
    """Whether the point ``raw`` encodes has small order (8·A is the identity). Anyone can forge signatures
    that verify under such a key, so it can never be trusted. ``False`` when ``raw`` is not a point."""
    point = _decode_point(raw)
    if point is None:
        return False
    x, y = point
    z = 1
    for _ in range(3):  # extended-coordinate doubling, RFC 8032 §5.1.4 (T is not needed)
        a, b, c = x * x % _P, y * y % _P, 2 * z * z % _P
        h = (a + b) % _P
        e = (h - (x + y) * (x + y)) % _P
        g = (a - b) % _P
        f = (c + g) % _P
        x, y, z = e * f % _P, g * h % _P, f * g % _P
    return x == 0 and (y - z) % _P == 0


def fingerprint(public_raw: bytes) -> str:
    """The full SHA-256 of a raw public key in groups of four hex digits, to confirm out of band.
    Its first 16 hex digits are the key id."""
    digest = hashlib.sha256(public_raw).hexdigest()
    return " ".join(digest[i : i + 4] for i in range(0, len(digest), 4))


def _require_shared_write(ctx: RequestContext) -> None:
    if not ctx.can_write_shared:
        raise PackageError("SHARED_WRITE_FORBIDDEN", "only platform administrators manage trusted publishers")


def _web_rows(conn: Connection) -> list[Any]:
    return list(
        conn.execute(
            text(
                "SELECT publisher_id, publisher, key_id, public_key, note, added_by, added_at, revoked_by, "
                "revoked_at FROM trusted_publisher ORDER BY publisher, added_at"
            )
        ).all()
    )


def effective_trust(
    conn: Connection, ctx: RequestContext, env_trusted: Mapping[str, list[str]]
) -> dict[str, list[str]]:
    """Publisher → base64 keys this instance accepts: the environment's starting list plus active web
    entries, minus every key id revoked in the database (a revocation also overrides the environment)."""
    _require_shared_write(ctx)
    rows = _web_rows(conn)
    revoked = {r.key_id for r in rows if r.revoked_at is not None}
    merged: dict[str, list[str]] = {}

    def add(name: str, key_b64: str) -> None:
        raw = _unb64(key_b64, "UNTRUSTED_PUBLISHER", "trusted key")
        keys = merged.setdefault(name, [])
        if key_id(raw) not in revoked and key_b64 not in keys:
            keys.append(key_b64)

    for name, keys in env_trusted.items():
        for k in keys:
            add(name, k)
    for r in rows:
        if r.revoked_at is None:
            add(r.publisher, _b64(bytes(r.public_key)))
    return {name: keys for name, keys in merged.items() if keys}


def list_trusted(
    conn: Connection, ctx: RequestContext, env_trusted: Mapping[str, list[str]]
) -> list[dict[str, Any]]:
    """Every trusted publisher key, from the environment (``env``, read-only) and the web app (``web``),
    with its key id, fingerprint and revoked state. Public keys only."""
    _require_shared_write(ctx)
    rows = _web_rows(conn)
    revoked = {r.key_id for r in rows if r.revoked_at is not None}
    out: list[dict[str, Any]] = []
    for name, keys in sorted(env_trusted.items()):
        for k in keys:
            raw = _unb64(k, "UNTRUSTED_PUBLISHER", "trusted key")
            out.append(
                {
                    "source": "env", "publisher_id": None, "publisher": name, "key_id": key_id(raw),
                    "fingerprint": fingerprint(raw), "public_key": k, "note": None, "added_by": None,
                    "added_at": None, "revoked": key_id(raw) in revoked, "revoked_at": None,
                }
            )  # fmt: skip
    for r in rows:
        raw = bytes(r.public_key)
        out.append(
            {
                "source": "web", "publisher_id": r.publisher_id, "publisher": r.publisher, "key_id": r.key_id,
                "fingerprint": fingerprint(raw), "public_key": _b64(raw), "note": r.note,
                "added_by": r.added_by, "added_at": r.added_at,
                "revoked": r.key_id in revoked, "revoked_at": r.revoked_at,
            }
        )  # fmt: skip
    return out


def _public_key(value: str) -> bytes:
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PackageError("KEY_INVALID", "the public key is not valid base64") from exc
    if len(raw) != 32:
        raise PackageError("KEY_INVALID", "an Ed25519 public key is 32 bytes (base64 of the raw key)")
    if not is_ed25519_point(raw):
        raise PackageError("KEY_INVALID", "the value is not an Ed25519 public key")
    if is_small_order(raw):
        raise PackageError("KEY_INVALID", "the key has small order and cannot be trusted")
    return raw


def add_trusted(
    conn: Connection,
    ctx: RequestContext,
    publisher: str,
    public_key: str,
    *,
    expected_key_id: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Trust a publisher key (public key only). ``expected_key_id``, when given, must match the key's id
    (the export side's scheme). A key revoked before can never be trusted again."""
    _require_shared_write(ctx)
    raw = _public_key(public_key)
    kid = key_id(raw)
    if expected_key_id is not None and expected_key_id.strip().lower() != kid:
        raise PackageError("KEY_ID_MISMATCH", f"the key's id is {kid}, not {expected_key_id.strip()}")
    existing = conn.execute(
        text("SELECT publisher, revoked_at FROM trusted_publisher WHERE key_id = :k"), {"k": kid}
    ).all()
    if any(r.revoked_at is not None for r in existing):
        raise PackageError("KEY_REVOKED", f"key {kid} was revoked and can never be trusted again")
    if any(r.publisher == publisher for r in existing):
        raise PackageError("TRUSTED_KEY_EXISTS", f"key {kid} of {publisher!r} is already trusted")
    publisher_id = conn.execute(
        text(
            "INSERT INTO trusted_publisher (publisher, key_id, public_key, note, added_by) "
            "VALUES (:p, :k, :raw, :n, :by) RETURNING publisher_id"
        ),
        {"p": publisher, "k": kid, "raw": raw, "n": note or None, "by": ctx.principal.principal_id},
    ).scalar_one()
    audit.record(
        conn, ctx, "publisher.trusted", tenant_id=None, object_ref=f"trusted_publisher:{publisher_id}",
        details={"publisher": publisher, "key_id": kid},
    )  # fmt: skip
    return {
        "publisher_id": publisher_id, "source": "web", "publisher": publisher, "key_id": kid,
        "fingerprint": fingerprint(raw), "public_key": _b64(raw), "note": note or None, "revoked": False,
    }  # fmt: skip


def revoke_trusted(conn: Connection, ctx: RequestContext, publisher_id: UUID) -> dict[str, Any]:
    """Revoke a web-trusted key for good: its key id is refused from now on, also when it is listed in the
    environment."""
    _require_shared_write(ctx)
    row = conn.execute(
        text(
            "SELECT publisher, key_id, revoked_at FROM trusted_publisher WHERE publisher_id = :i FOR UPDATE"
        ),
        {"i": publisher_id},
    ).first()
    if row is None:
        raise PackageError("NOT_FOUND", f"trusted publisher {publisher_id} not found")
    if row.revoked_at is not None:
        raise PackageError("ALREADY_REVOKED", f"key {row.key_id} of {row.publisher!r} is already revoked")
    revoked_at = conn.execute(
        text(
            "UPDATE trusted_publisher SET revoked_at = now(), revoked_by = :by WHERE publisher_id = :i "
            "RETURNING revoked_at"
        ),
        {"i": publisher_id, "by": ctx.principal.principal_id},
    ).scalar_one()
    audit.record(
        conn, ctx, "publisher.revoked", tenant_id=None, object_ref=f"trusted_publisher:{publisher_id}",
        details={"publisher": row.publisher, "key_id": row.key_id},
    )  # fmt: skip
    return {
        "publisher_id": publisher_id, "publisher": row.publisher, "key_id": row.key_id, "revoked": True,
        "revoked_at": revoked_at,
    }  # fmt: skip


# ----------------------------------------------------------------------------------------------- policy
def _package(conn: Connection, package_id: UUID) -> Any:
    row = conn.execute(
        text(
            "SELECT package_id, tenant_id, scope, code, title, product_id FROM knowledge_package "
            "WHERE package_id = :p"
        ),
        {"p": package_id},
    ).first()
    if row is None:
        raise PackageError("NOT_FOUND", f"package {package_id} not found")
    return row


def _version(conn: Connection, package_id: UUID, semver: str) -> Any:
    row = conn.execute(
        text("SELECT package_version_id, status FROM package_version WHERE package_id = :p AND semver = :s"),
        {"p": package_id, "s": semver},
    ).first()
    if row is None:
        raise PackageError("NOT_FOUND", f"package version {semver} not found")
    return row


def _licence_reason(key: str, lic: EffectiveLicence) -> dict[str, Any] | None:
    if lic.disclosure_policy == "INTERNAL_ONLY":
        return {"code": "INTERNAL_ONLY_EVIDENCE", "item": key, "detail": f"{lic.name} is internal only"}
    if not lic.cross_client_reuse:
        return {
            "code": "LICENCE_NOT_CLEARED",
            "item": key,
            "detail": f"{lic.name} does not allow cross-client reuse",
        }
    return None


def _licence_reasons(conn: Connection, package_version_id: UUID) -> list[dict[str, Any]]:
    """Licence lineage of every member, across *all* versions of its entity (later versions made by a normal
    change set carry no evidence of their own). Transact application/field knowledge is Temenos-derived by
    default: without Temenos-licence evidence it needs the global Temenos licence to be cleared."""
    members = conn.execute(
        text(
            "SELECT e.entity_id, e.canonical_key, e.kind FROM package_member m "
            "JOIN entity_version v ON v.version_id = m.entity_version_id "
            "JOIN knowledge_entity e ON e.entity_id = v.entity_id WHERE m.package_version_id = :pv ORDER BY 2"
        ),
        {"pv": package_version_id},
    ).all()
    member_ids = [m.entity_id for m in members]
    # entities merged (directly or through a chain) into a member count as that member; the merge walk ignores
    # row-level security, so merged entities this principal cannot see fail closed; a chain deeper than the
    # walk's limit is truncated and fails closed too
    merged = conn.execute(
        text("SELECT entity_id, member_id, truncated FROM gnosis_merged_into(CAST(:ids AS uuid[]))"),
        {"ids": member_ids},
    ).all()
    owner: dict[UUID, UUID] = {m: m for m in member_ids} | {r.entity_id: r.member_id for r in merged}
    visible = set(
        conn.execute(
            text("SELECT entity_id FROM knowledge_entity WHERE entity_id = ANY (:ids)"),
            {"ids": [r.entity_id for r in merged]},
        ).scalars()
    )
    hidden = {r.member_id for r in merged if r.entity_id not in visible}
    too_deep = {r.member_id for r in merged if r.truncated}
    lineage = conn.execute(
        text(
            """SELECT DISTINCT v.entity_id, a.licence_id, ev.tenant_id, ev.locator->>'origin_tenant' AS origin
               FROM entity_version v
               JOIN evidence_link el ON el.entity_version_id = v.version_id
               LEFT JOIN evidence ev ON ev.evidence_id = el.evidence_id
               LEFT JOIN source_artifact a ON a.artifact_id = ev.artifact_id
               WHERE v.entity_id = ANY (:ids)"""
        ),
        {"ids": list(owner)},
    ).all()
    by_entity: dict[UUID, list[Any]] = {}
    for row in lineage:
        by_entity.setdefault(owner[row.entity_id], []).append(row)
    reasons: list[dict[str, Any]] = []
    for entity_id, key, kind in members:
        found: list[dict[str, Any]] = []
        if entity_id in hidden:
            found.append(
                {
                    "code": "EVIDENCE_NOT_VISIBLE",
                    "item": key,
                    "detail": "an entity merged into it cannot be checked here",
                }
            )
        if entity_id in too_deep:
            found.append(
                {
                    "code": "LINEAGE_TOO_DEEP",
                    "item": key,
                    "detail": "its merge chain is longer than the 32 merges that can be checked",
                }
            )
        temenos = False
        for _, licence_id, tenant_id, origin in by_entity.get(entity_id, []):
            if licence_id is None:  # evidence of an organisation this principal may not see: fail closed
                found.append(
                    {
                        "code": "EVIDENCE_NOT_VISIBLE",
                        "item": key,
                        "detail": "its evidence cannot be checked here",
                    }
                )
                continue
            temenos = temenos or licence_id == TEMENOS_LICENCE
            lic = effective_licence(conn, licence_id, tenant_id or (UUID(origin) if origin else None))
            reason = _licence_reason(key, lic) if lic is not None else None
            if reason:
                found.append(reason)
        if kind in TRANSACT_KINDS and not temenos:
            lic = effective_licence(conn, TEMENOS_LICENCE, None)
            reason = _licence_reason(key, lic) if lic is not None else None
            if reason:
                found.append(
                    {**reason, "detail": f"Transact knowledge without licence lineage; {reason['detail']}"}
                )
        reasons += [dict(t) for t in {tuple(sorted(r.items())) for r in found}]
    return sorted(reasons, key=lambda r: (r["item"] or "", r["code"]))


def check_distributable(conn: Connection, package_id: UUID, semver: str) -> tuple[Any, Any]:
    """Raise ``DISTRIBUTION_BLOCKED`` unless this package version may leave the instance."""
    pkg = _package(conn, package_id)
    pv = _version(conn, package_id, semver)
    reasons: list[dict[str, Any]] = []
    if pv.status != "PUBLISHED":
        reasons.append({"code": "NOT_PUBLISHED", "item": None, "detail": f"version {semver} is {pv.status}"})
    if pkg.tenant_id is not None:
        reasons.append(
            {"code": "NOT_SHARED", "item": None, "detail": "the package belongs to one organisation"}
        )
    if pkg.scope not in DISTRIBUTABLE_SCOPES:
        reasons.append({"code": "SCOPE", "item": None, "detail": f"{pkg.scope} packages are not distributed"})
    sensitive = conn.execute(
        text(
            "SELECT e.canonical_key, v.sensitivity FROM package_member m "
            "JOIN entity_version v ON v.version_id = m.entity_version_id "
            "JOIN knowledge_entity e ON e.entity_id = v.entity_id "
            "WHERE m.package_version_id = :pv AND v.sensitivity <> ALL (:ok) ORDER BY 1"
        ),
        {"pv": pv.package_version_id, "ok": sorted(DISTRIBUTABLE_SENSITIVITY)},
    )
    reasons += [{"code": "SENSITIVITY", "item": k, "detail": f"sensitivity {s}"} for k, s in sensitive]
    reasons += _licence_reasons(conn, pv.package_version_id)
    if reasons:
        raise DistributionBlocked(reasons)
    return pkg, pv


# ----------------------------------------------------------------------------------------------- export
def export_bundle(
    conn: Connection, ctx: RequestContext, package_id: UUID, semver: str, signer: Signer
) -> dict[str, Any]:
    pkg, pv = check_distributable(conn, package_id, semver)
    found = packages.get_manifest(conn, package_id, semver)
    if found is None or not found["intact"]:
        raise PackageError("MANIFEST_MISMATCH", "the version no longer matches its recorded manifest hash")
    product_code = (
        conn.execute(text("SELECT code FROM product WHERE product_id = :p"), {"p": pkg.product_id}).scalar()
        if pkg.product_id
        else None
    )
    items = packages.bundle_members(conn, pv.package_version_id)
    bundle = sign(
        {
            "format": BUNDLE_FORMAT,
            "publisher": signer.name,
            "key_id": signer.key_id,
            "exported_at": datetime.now(UTC).isoformat(),
            "package": {"code": pkg.code, "scope": pkg.scope, "semver": semver, "title": pkg.title},
            "product_code": product_code,
            "manifest": found["manifest"],
            "manifest_sha256": found["sha256"],
            "items": items,
        },
        signer,
    )
    audit.record(
        conn, ctx, "package.exported", tenant_id=None, object_ref=f"package:{package_id}",
        details={"semver": semver, "items": len(items), "key_id": signer.key_id},
    )  # fmt: skip
    return bundle


def export_latest(conn: Connection, ctx: RequestContext, code: str, signer: Signer) -> dict[str, Any]:
    """Central mode: the latest published version of a shared package, by code."""
    package_id = packages.shared_package_by_code(conn, code)
    semver = packages.latest_published(conn, package_id) if package_id else None
    if package_id is None or semver is None:
        raise PackageError("NOT_FOUND", f"no published shared package {code!r}")
    return export_bundle(conn, ctx, package_id, semver, signer)


# ----------------------------------------------------------------------------------------------- import
_BUNDLE_SHAPE: dict[str, type | tuple[type, ...]] = {
    "publisher": str,
    "key_id": str,
    "signature": str,
    "manifest": dict,
    "manifest_sha256": str,
    "items": list,
    "package": dict,
}


def _invalid(detail: str) -> PackageError:
    return PackageError("BUNDLE_INVALID", detail)


def _has_nul(value: Any) -> bool:
    """Whether a NUL character occurs in any string of ``value`` (dict keys included). PostgreSQL text and
    jsonb cannot store one. Walk the values: the canonical JSON escapes NUL as text."""
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(v) for v in value)
    return False


def _check_shape(bundle: dict[str, Any]) -> None:
    """Types of everything verification and import read (a validly signed bundle can still be malformed)."""
    if _has_nul(bundle):
        raise _invalid("bundle contains a NUL character")
    for field_, kind in _BUNDLE_SHAPE.items():
        if field_ not in bundle:
            raise _invalid(f"bundle has no {field_}")
        if not isinstance(bundle[field_], kind):
            raise _invalid(f"bundle {field_} has the wrong type")
    if bundle.get("product_code") is not None and not isinstance(bundle["product_code"], str):
        raise _invalid("bundle product_code has the wrong type")
    _check_package(bundle["package"])
    _check_members(bundle)


def _check_package(pkg: dict[str, Any]) -> None:
    for field_ in ("code", "semver", "scope"):
        if not isinstance(pkg.get(field_), str):
            raise _invalid(f"package has no {field_}")
    try:
        SemVer.parse(pkg["semver"])
    except ValueError as exc:
        raise _invalid(f"package semver {pkg['semver']!r} is not a semantic version") from exc


def _check_members(bundle: dict[str, Any]) -> None:
    members = bundle["manifest"].get("members")
    if not isinstance(members, list):
        raise _invalid("manifest has no members")
    for where, rows in (("manifest member", members), ("item", bundle["items"])):
        for row in rows:
            if not isinstance(row, dict):
                raise _invalid(f"a {where} is not an object")
            for field_ in ("entity_id", "version_id"):
                if not isinstance(row.get(field_), str):
                    raise _invalid(f"a {where} has no {field_}")


def verify_bundle(bundle: Any, trusted: Mapping[str, list[str]]) -> None:
    """Raise unless ``bundle`` is a well-formed bundle signed by a trusted publisher key. Anything malformed
    is ``BUNDLE_INVALID`` (never an unexpected error), even when it is validly signed."""
    try:
        _verify_bundle(bundle, trusted)
    except PackageError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _invalid(f"malformed bundle ({type(exc).__name__})") from exc


def _verify_bundle(bundle: Any, trusted: Mapping[str, list[str]]) -> None:
    if not isinstance(bundle, dict) or bundle.get("format") != BUNDLE_FORMAT:
        raise PackageError("BUNDLE_INVALID", f"not a {BUNDLE_FORMAT} document")
    _check_shape(bundle)
    keys = trusted.get(str(bundle["publisher"]))
    if not keys:
        raise PackageError("UNTRUSTED_PUBLISHER", f"publisher {bundle['publisher']!r} is not trusted here")
    by_id = {key_id(raw): raw for raw in (_unb64(k, "UNTRUSTED_PUBLISHER", "trusted key") for k in keys)}
    public_raw = by_id.get(str(bundle["key_id"]))
    if public_raw is None:
        raise PackageError(
            "UNTRUSTED_PUBLISHER", f"key {bundle['key_id']} of {bundle['publisher']!r} is not trusted"
        )
    body = {k: v for k, v in bundle.items() if k != "signature"}
    try:
        Ed25519PublicKey.from_public_bytes(public_raw).verify(
            _unb64(bundle["signature"], "BAD_SIGNATURE", "signature"), canonical_json(body)
        )
    except (InvalidSignature, ValueError) as exc:
        raise PackageError("BAD_SIGNATURE", "the bundle signature does not verify") from exc
    manifest = bundle["manifest"]
    if packages.manifest_sha256(manifest).hex() != bundle["manifest_sha256"]:
        raise PackageError("MANIFEST_MISMATCH", "manifest hash does not match")
    members = {(m["entity_id"], m["version_id"]) for m in manifest["members"]}
    if {(i["entity_id"], i["version_id"]) for i in bundle["items"]} != members:
        raise PackageError("MANIFEST_MISMATCH", "items are not the manifest's members")
    if (bundle["package"].get("code"), bundle["package"].get("semver")) != (
        manifest.get("package"),
        manifest.get("semver"),
    ):
        raise PackageError("MANIFEST_MISMATCH", "package code/version differ from the manifest")
    if bundle["package"].get("scope") not in DISTRIBUTABLE_SCOPES:
        raise PackageError("BUNDLE_INVALID", "only GENERIC and PRODUCT packages are distributed")


def _item_content(item: Any, product_id: UUID | None) -> DraftContent:
    """The draft content of one bundle item; ``BUNDLE_INVALID`` when the item is missing or mistyped."""
    if _has_nul(item):
        raise _invalid("an item contains a NUL character")
    try:
        return _draft_content(item, product_id)
    except PackageError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as exc:  # pydantic's ValidationError too
        key = item.get("canonical_key") if isinstance(item, dict) else None
        raise _invalid(f"item {key or '?'} is not valid knowledge ({type(exc).__name__})") from exc


def _draft_content(item: Mapping[str, Any], product_id: UUID | None) -> DraftContent:
    scope = item["scope"]
    return DraftContent(
        kind=item["kind"],
        scope=scope,
        shared=True,
        product_id=product_id if scope == "PRODUCT" else None,
        canonical_key=item["canonical_key"],
        name=item["name"],
        definition=item["definition"],
        attributes=item["attributes"] or {},
        domain_codes=item["domain_codes"],
        epistemic_class=item["epistemic_class"],
        financial_significance=item["financial_significance"],
        status="CANDIDATE",
        confidence=item["confidence"],
        sensitivity=item["sensitivity"],
        release_from=item["release_from"],
        release_to=item["release_to"],
    )


def _latest_imported(conn: Connection, code: str) -> SemVer | None:
    versions = conn.execute(
        text("SELECT semver FROM package_import WHERE package_code = :c"), {"c": code}
    ).scalars()
    parsed = [SemVer.parse(v) for v in versions]
    return max(parsed) if parsed else None


def import_bundle(
    conn: Connection, ctx: RequestContext, bundle: Any, trusted: Mapping[str, list[str]]
) -> dict[str, Any]:
    """Verify and import a bundle as shared CANDIDATE drafts (source PACKAGE) for normal human review.
    ``trusted`` is the environment's starting list; the web app's entries and revocations apply on top."""
    if not ctx.can_write_shared:
        raise PackageError("SHARED_WRITE_FORBIDDEN", "only platform administrators import packages")
    verify_bundle(bundle, effective_trust(conn, ctx, trusted))
    product_id: UUID | None = None
    if bundle.get("product_code"):
        product_id = conn.execute(
            text("SELECT product_id FROM product WHERE code = :c"), {"c": bundle["product_code"]}
        ).scalar()
        if product_id is None:
            raise PackageError("NOT_FOUND", f"product {bundle['product_code']} is not registered here")
    import_id = uuid.uuid4()
    batch_ref = f"package-import:{import_id}"
    pending = {
        json.dumps(p, sort_keys=True)
        for p in conn.execute(
            text("SELECT proposal FROM capture_draft WHERE status = 'PENDING' AND source = 'PACKAGE'")
        ).scalars()
    }
    drafts: list[NewDraft] = []
    unchanged = 0
    for item in bundle["items"]:
        content = _item_content(item, product_id)
        proposal = json.dumps(json.loads(content.model_dump_json()), sort_keys=True)
        if matches_current(conn, None, content) or proposal in pending:
            unchanged += 1
            continue
        pkg = bundle["package"]
        drafts.append(
            NewDraft(content=content, excerpt=f"{pkg['code']} {pkg['semver']} from {bundle['publisher']}")
        )
    ids = create_drafts(conn, ctx, drafts, source="PACKAGE", batch_ref=batch_ref) if drafts else []
    stats: dict[str, Any] = {"items": len(bundle["items"]), "drafts": len(ids), "unchanged": unchanged}
    latest = _latest_imported(conn, bundle["package"]["code"])
    if latest is not None and SemVer.parse(bundle["package"]["semver"]) < latest:
        # still allowed (and still human-reviewed), but never silent: a replay or downgrade
        stats["downgrade"] = True
        stats["warning"] = f"version {bundle['package']['semver']} is older than {latest}, imported before"
    conn.execute(
        text(
            "INSERT INTO package_import (import_id, tenant_id, publisher, key_id, package_code, semver, "
            "scope, product_code, bundle_sha256, batch_ref, stats, imported_by) "
            "VALUES (:i, NULL, :pub, :k, :code, :v, :scope, :prod, :sha, :b, CAST(:st AS jsonb), :by)"
        ),
        {
            "i": import_id,
            "pub": bundle["publisher"],
            "k": bundle["key_id"],
            "code": bundle["package"]["code"],
            "v": bundle["package"]["semver"],
            "scope": bundle["package"]["scope"],
            "prod": bundle.get("product_code"),
            "sha": hashlib.sha256(canonical_json(bundle)).digest(),
            "b": batch_ref,
            "st": json.dumps(stats),
            "by": ctx.principal.principal_id,
        },
    )
    audit.record(
        conn, ctx, "package.imported", tenant_id=None, object_ref=f"package_import:{import_id}",
        details={"package": bundle["package"]["code"], "semver": bundle["package"]["semver"],
                 "publisher": bundle["publisher"], "key_id": bundle["key_id"], **stats},
    )  # fmt: skip
    return {"import_id": import_id, "batch_ref": batch_ref, "draft_ids": ids, **stats}


def list_imports(conn: Connection, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT import_id, publisher, key_id, package_code, semver, scope, product_code, batch_ref, "
            "stats, imported_at FROM package_import ORDER BY imported_at DESC LIMIT :n"
        ),
        {"n": limit},
    ).mappings()
    return [dict(r) for r in rows]
