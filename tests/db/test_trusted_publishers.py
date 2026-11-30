"""Trusted publishers managed in the web app, malformed signed bundles, licence lineage across merges.

AC2 add/list/revoke and who may; AC3 import trust (web, env, revoked overrides env); AC4 the signing seed
never leaves; AC5 a malformed signed bundle is a 422; AC6 evidence on merged-away entities blocks export.
"""

from __future__ import annotations

import base64
import copy
import json
import secrets
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text

from gnosis.review import distribution as dist
from tests.db.conftest import World
from tests.db.test_distribution import (
    SEED,
    SIGNER,
    STEWARD,
    STEWARD_TOKEN,
    TEMENOS,
    Api,
    add_evidence,
    app,
    blocked,
    product,
    published,
    token,
    verified_shared,
)
from tests.unit.test_distribution_bundle import NON_CANONICAL, SMALL_ORDER

pytestmark = [pytest.mark.db, pytest.mark.security]

ADMIN = token("user:platform-admin", roles=(STEWARD,), shared=True, admin=True)
PATH = "/v1/distribution/trusted-publishers"


@pytest.fixture
def nodes(app_engine: Engine, second_instance: Engine) -> Iterator[dict[str, Api]]:
    trusted = json.dumps({"svarm": SIGNER.describe()["public_key"]})
    with (
        app(app_engine, signing_key=SEED, publisher_name="svarm") as a,
        app(second_instance, trusted_publishers=trusted) as b,
    ):
        yield {"a": Api(a), "b": Api(b)}


def signer(prefix: str) -> dist.Signer:
    return dist.Signer.from_seed(
        f"{prefix}-{uuid.uuid4().hex[:8]}", base64.b64encode(secrets.token_bytes(32)).decode()
    )


def public(s: dist.Signer) -> str:
    return s.describe()["public_key"]


def resign(bundle: dict[str, Any], s: dist.Signer) -> dict[str, Any]:
    return dist.sign({**bundle, "publisher": s.name, "key_id": s.key_id}, s)


def exported_bundle(a: Api, owner_engine: Engine, second_owner_url: str) -> dict[str, Any]:
    """A real bundle of instance A whose product is also registered on instance B."""
    _, (prod_a, _) = product(owner_engine, second_owner_url)
    verified_shared(a, prod_a, f"Trust term {uuid.uuid4().hex[:6]}")
    pid, semver = published(a, prod_a)
    bundle: dict[str, Any] = a.call("GET", f"/v1/packages/{pid}/versions/{semver}/export", STEWARD_TOKEN)
    return bundle


def audit_actions(owner_url_or_engine: Engine | str, publisher_id: str) -> list[str]:
    eng = create_engine(owner_url_or_engine) if isinstance(owner_url_or_engine, str) else owner_url_or_engine
    with eng.connect() as c:
        actions = list(
            c.execute(
                text("SELECT action FROM audit_event WHERE object_ref = :r ORDER BY seq"),
                {"r": f"trusted_publisher:{publisher_id}"},
            ).scalars()
        )
    if isinstance(owner_url_or_engine, str):
        eng.dispose()
    return actions


# ---------------------------------------------------------------------------------------------- AC2
def test_admin_adds_lists_and_revokes_and_others_are_refused(
    nodes: dict[str, Api], owner_engine: Engine
) -> None:
    a = nodes["a"]
    s = signer("ac2")
    body = {"publisher": s.name, "public_key": public(s), "key_id": s.key_id, "note": "confirmed by phone"}
    # who may not: an author, a steward without platform administration, an administrator without shared write
    author = token("user:author")
    steward = token("user:steward", roles=(STEWARD,), shared=True)
    no_shared = token("user:admin-no-shared", admin=True)
    for tok, code in (
        (author, "ADMIN_REQUIRED"),
        (steward, "ADMIN_REQUIRED"),
        (no_shared, "SHARED_WRITE_FORBIDDEN"),
    ):
        assert a.call("POST", PATH, tok, status=403, body=body)["gnosis_code"] == code
        assert a.call("GET", PATH, tok, status=403)["gnosis_code"] == code
        assert a.call("POST", f"{PATH}/{uuid.uuid4()}:revoke", tok, status=403)["gnosis_code"] == code

    added = a.call("POST", PATH, ADMIN, status=201, body=body)
    assert (added["source"], added["key_id"], added["revoked"]) == ("web", s.key_id, False)
    assert added["fingerprint"].replace(" ", "").startswith(s.key_id)
    listed = {(p["source"], p["publisher"]): p for p in a.call("GET", PATH, ADMIN)["publishers"]}
    entry = listed[("web", s.name)]
    assert (entry["publisher_id"], entry["note"], entry["revoked"]) == (
        added["publisher_id"],
        "confirmed by phone",
        False,
    )
    # the same key again; a key id that does not match; extra fields
    assert a.call("POST", PATH, ADMIN, status=409, body=body)["gnosis_code"] == "TRUSTED_KEY_EXISTS"
    mismatch = {**body, "key_id": "0" * 16}
    assert a.call("POST", PATH, ADMIN, status=422, body=mismatch)["gnosis_code"] == "KEY_ID_MISMATCH"
    a.call("POST", PATH, ADMIN, status=422, body={**body, "private_key": SEED})

    pid = added["publisher_id"]
    a.call("POST", f"{PATH}/{uuid.uuid4()}:revoke", ADMIN, status=404)
    revoked = a.call("POST", f"{PATH}/{pid}:revoke", ADMIN)
    assert revoked["revoked"] is True and revoked["revoked_at"]
    assert a.call("POST", f"{PATH}/{pid}:revoke", ADMIN, status=409)["gnosis_code"] == "ALREADY_REVOKED"
    # a revoked key can never be trusted again, under any publisher name
    assert a.call("POST", PATH, ADMIN, status=409, body=body)["gnosis_code"] == "KEY_REVOKED"
    again = {**body, "publisher": f"{s.name}-renamed", "key_id": None}
    assert a.call("POST", PATH, ADMIN, status=409, body=again)["gnosis_code"] == "KEY_REVOKED"
    entry = {p["publisher_id"]: p for p in a.call("GET", PATH, ADMIN)["publishers"]}[pid]
    assert entry["revoked"] is True and entry["revoked_at"]
    assert audit_actions(owner_engine, pid) == ["publisher.trusted", "publisher.revoked"]


@pytest.mark.parametrize(
    "key",
    [
        "not base64!",
        base64.b64encode(b"short").decode(),
        base64.b64encode(b"\xff" * 31 + b"\x7f").decode(),  # 32 bytes, not a curve point
        *(base64.b64encode(bytes.fromhex(h)).decode() for h in SMALL_ORDER.values()),
        *(base64.b64encode(bytes.fromhex(h)).decode() for h in NON_CANONICAL.values()),
    ],
    ids=[
        "not base64",
        "wrong length",
        "not a point",
        *(f"small order: {k}" for k in SMALL_ORDER),
        *(f"non-canonical: {k}" for k in NON_CANONICAL),
    ],
)
def test_invalid_keys_are_refused(nodes: dict[str, Api], key: str) -> None:
    body = {"publisher": "svarm-invalid", "public_key": key}
    assert nodes["a"].call("POST", PATH, ADMIN, status=422, body=body)["gnosis_code"] == "KEY_INVALID"


# ---------------------------------------------------------------------------------------------- AC3
def test_import_trusts_web_keys_and_revocation_overrides_env(
    nodes: dict[str, Api], owner_engine: Engine, second_owner_url: str, second_instance: Engine
) -> None:
    a, b = nodes["a"], nodes["b"]
    bundle = exported_bundle(a, owner_engine, second_owner_url)
    web = signer("web")
    by_web = resign(bundle, web)
    assert (
        b.call("POST", "/v1/package-imports", ADMIN, status=403, body=by_web)["gnosis_code"]
        == "UNTRUSTED_PUBLISHER"
    )
    added = b.call("POST", PATH, ADMIN, status=201, body={"publisher": web.name, "public_key": public(web)})
    assert b.call("POST", "/v1/package-imports", ADMIN, status=201, body=by_web)["drafts"] == 1
    # shared writers see the effective trust; other callers only the environment's starting list
    mine = b.call("GET", "/v1/distribution/publisher", ADMIN)
    assert mine["web_managed"] is True and {"publisher": web.name, "key_ids": [web.key_id]} in mine["trusted"]
    service = token("svc:client", human=False)
    theirs = b.call("GET", "/v1/distribution/publisher", service, purpose="REPORTING")
    assert theirs["web_managed"] is False
    assert theirs["trusted"] == [{"publisher": "svarm", "key_ids": [SIGNER.key_id]}]
    b.call("POST", f"{PATH}/{added['publisher_id']}:revoke", ADMIN)
    assert (
        b.call("POST", "/v1/package-imports", ADMIN, status=403, body=by_web)["gnosis_code"]
        == "UNTRUSTED_PUBLISHER"
    )
    assert {"publisher": web.name, "key_ids": [web.key_id]} not in b.call(
        "GET", "/v1/distribution/publisher", ADMIN
    )["trusted"]
    assert audit_actions(second_owner_url, added["publisher_id"]) == [
        "publisher.trusted",
        "publisher.revoked",
    ]

    # a key in GNOSIS_TRUSTED_PUBLISHERS is trusted (env only), until it is revoked in the web app
    env = signer("env")
    by_env = resign(bundle, env)
    with app(second_instance, trusted_publishers=json.dumps({env.name: [public(env)]})) as client:
        c = Api(client)
        assert c.call("POST", "/v1/package-imports", ADMIN, status=201, body=by_env)["unchanged"] == 1
        listed = [p for p in c.call("GET", PATH, ADMIN)["publishers"] if p["publisher"] == env.name]
        assert [(p["source"], p["revoked"]) for p in listed] == [("env", False)]
        row = c.call("POST", PATH, ADMIN, status=201, body={"publisher": env.name, "public_key": public(env)})
        c.call("POST", f"{PATH}/{row['publisher_id']}:revoke", ADMIN)
        refused = c.call("POST", "/v1/package-imports", ADMIN, status=403, body=by_env)
        assert refused["gnosis_code"] == "UNTRUSTED_PUBLISHER"
        listed = [p for p in c.call("GET", PATH, ADMIN)["publishers"] if p["publisher"] == env.name]
        assert sorted((p["source"], p["revoked"]) for p in listed) == [("env", True), ("web", True)]
        assert env.name not in {
            t["publisher"] for t in c.call("GET", "/v1/distribution/publisher", ADMIN)["trusted"]
        }
    # the original publisher is unaffected
    assert b.call("POST", "/v1/package-imports", ADMIN, status=201, body=bundle)["unchanged"] == 1


# ---------------------------------------------------------------------------------------------- AC4
def test_signing_seed_never_leaves(nodes: dict[str, Api], owner_engine: Engine) -> None:
    a = nodes["a"]
    seed_raw = base64.b64decode(SEED)
    s = signer("ac4")
    responses = [
        a.call("GET", "/v1/distribution/publisher", ADMIN),
        a.call("GET", "/v1/distribution/publisher", token("svc:x", human=False), purpose="REPORTING"),
        a.call("POST", PATH, ADMIN, status=201, body={"publisher": s.name, "public_key": public(s)}),
        a.call("GET", PATH, ADMIN),
    ]
    responses.append(a.call("POST", f"{PATH}/{responses[2]['publisher_id']}:revoke", ADMIN))
    assert responses[0]["signing"]["public_key"] == public(SIGNER)
    for r in responses:
        dumped = json.dumps(r)
        assert SEED not in dumped and seed_raw.hex() not in dumped
    with owner_engine.connect() as c:
        hits = c.execute(
            text(
                "SELECT (SELECT count(*) FROM trusted_publisher WHERE public_key = :raw "
                "        OR position(:b64 IN coalesce(note, '') || publisher) > 0) + "
                "       (SELECT count(*) FROM audit_event WHERE position(:b64 IN details::text) > 0 "
                "        OR position(:hex IN details::text) > 0)"
            ),
            {"raw": seed_raw, "b64": SEED, "hex": seed_raw.hex()},
        ).scalar()
    assert hits == 0


# ---------------------------------------------------------------------------------------------- AC5
def test_malformed_signed_bundle_is_422_and_creates_nothing(
    nodes: dict[str, Api], owner_engine: Engine, second_owner_url: str, second_instance: Engine
) -> None:
    a, b = nodes["a"], nodes["b"]
    bundle = exported_bundle(a, owner_engine, second_owner_url)
    eng = create_engine(second_owner_url)
    count = text("SELECT count(*) FROM capture_draft WHERE source = 'PACKAGE'")
    with eng.connect() as c:
        before = c.execute(count).scalar()
    cases = []
    bad_item = copy.deepcopy(bundle)
    bad_item["items"][0]["confidence"] = "high"
    cases.append(bad_item)
    no_kind = copy.deepcopy(bundle)
    no_kind["items"][0].pop("kind")
    cases.append(no_kind)
    cases.append({**bundle, "package": ["not", "an", "object"]})
    cases.append({**bundle, "manifest": {**bundle["manifest"], "members": [{"entity_id": 1}]}})
    for case in cases:
        signed = dist.sign(case, SIGNER)
        r = b.call("POST", "/v1/package-imports", ADMIN, status=422, body=signed)
        assert r["gnosis_code"] == "BUNDLE_INVALID", r
    with eng.connect() as c:
        assert c.execute(count).scalar() == before
    eng.dispose()


def test_signed_bundle_with_nul_is_422_and_creates_nothing(  # CR m3, AC3
    nodes: dict[str, Api], owner_engine: Engine, second_owner_url: str
) -> None:
    a, b = nodes["a"], nodes["b"]
    bundle = exported_bundle(a, owner_engine, second_owner_url)
    eng = create_engine(second_owner_url)
    counts = text(
        "SELECT (SELECT count(*) FROM capture_draft WHERE source = 'PACKAGE'), (SELECT count(*) FROM package_import)"
    )
    with eng.connect() as c:
        before = tuple(c.execute(counts).one())
    in_name = copy.deepcopy(bundle)
    in_name["items"][0]["name"] = "Value\x00date"
    nested = copy.deepcopy(bundle)
    nested["items"][0]["attributes"] = {"notes": [{"text": "a\x00b"}]}
    for case in (in_name, nested):
        r = b.call("POST", "/v1/package-imports", ADMIN, status=422, body=dist.sign(case, SIGNER))
        assert r["gnosis_code"] == "BUNDLE_INVALID" and "NUL" in r["detail"], r
    with eng.connect() as c:
        assert tuple(c.execute(counts).one()) == before
    eng.dispose()


# ---------------------------------------------------------------------------------------------- AC6
def merged_entity(owner: Engine, into: str, *, tenant: Any = None, env: Any = None) -> str:
    """An entity merged into ``into`` (with one version), as a merge leaves it."""
    scope, kind = ("SITE", "site_field") if tenant else ("PRODUCT", "glossary_term")
    with owner.begin() as c:
        entity = c.execute(
            text(
                "INSERT INTO knowledge_entity (tenant_id, scope, kind, canonical_key, environment_id, merged_into) "
                "VALUES (:t, :s, :k, :key, :e, :m) RETURNING entity_id"
            ),
            {"t": tenant, "s": scope, "k": kind, "key": f"merged:{uuid.uuid4().hex}", "e": env, "m": into},
        ).scalar_one()
        version: str = str(
            c.execute(
                text(
                    "INSERT INTO entity_version (entity_id, tenant_id, version_no, status, name, epistemic_class, "
                    "verification_basis, produced_by, content_hash) VALUES (:e, :t, 1, 'OBSERVED', 'merged', "
                    "'FACT', 'SOURCE_METADATA', 'test', sha256(gen_random_uuid()::text::bytea)) RETURNING version_id"
                ),
                {"e": entity, "t": tenant},
            ).scalar_one()
        )
    return version


def entity_of(owner: Engine, version_id: str) -> str:
    with owner.connect() as c:
        return str(
            c.execute(
                text("SELECT entity_id FROM entity_version WHERE version_id = :v"), {"v": version_id}
            ).scalar()
        )


def test_evidence_on_merged_entities_blocks_export_until_cleared(
    nodes: dict[str, Api], owner_engine: Engine, world: World
) -> None:
    a = nodes["a"]
    admin = token("user:svarm-admin", shared=True, admin=True)
    _, (prod,) = product(owner_engine)
    member = verified_shared(a, prod, "Surviving term")
    # direct merge: Temenos evidence on the merged-away entity counts for the survivor
    merged_version = merged_entity(owner_engine, member["entity_id"])
    add_evidence(owner_engine, merged_version, TEMENOS, origin=world.tenant_a)
    pid, semver = published(a, prod)
    assert "LICENCE_NOT_CLEARED" in blocked(a, pid, semver)
    a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": True})
    try:
        assert a.call("GET", f"/v1/packages/{pid}/versions/{semver}/export", STEWARD_TOKEN)["signature"]
    finally:
        a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": False})
    assert "LICENCE_NOT_CLEARED" in blocked(a, pid, semver)

    # two hops: evidence on an entity merged into an entity that was merged into the member
    _, (prod2,) = product(owner_engine)
    member2 = verified_shared(a, prod2, "Second survivor")
    first = merged_entity(owner_engine, member2["entity_id"])
    second = merged_entity(owner_engine, entity_of(owner_engine, first))
    add_evidence(owner_engine, second, TEMENOS, origin=world.tenant_a)
    pid2, semver2 = published(a, prod2)
    assert "LICENCE_NOT_CLEARED" in blocked(a, pid2, semver2)

    # a client's own entity merged into shared knowledge: a central caller that cannot see it fails closed
    _, (prod3,) = product(owner_engine)
    member3 = verified_shared(a, prod3, "Third survivor")
    merged_entity(owner_engine, member3["entity_id"], tenant=world.tenant_a, env=world.env_a)
    code = f"svarm/merged-{uuid.uuid4().hex[:6]}"
    published(a, prod3, code)
    service_b = token("svc:client-b", tenants={world.code_b: world.tenant_b}, human=False)
    r = a.call(
        "GET", f"/v1/packages/by-code/{code}/latest/export", service_b, status=409, purpose="REPORTING"
    )
    assert r["gnosis_code"] == "DISTRIBUTION_BLOCKED" and "EVIDENCE_NOT_VISIBLE" in r["detail"]


def test_merge_chain_deeper_than_the_limit_blocks_export(  # CR m2, AC2
    nodes: dict[str, Api], owner_engine: Engine
) -> None:
    a = nodes["a"]
    _, (prod,) = product(owner_engine)
    member = verified_shared(a, prod, "Deeply merged term")
    pid, semver = published(a, prod)
    previous = member["entity_id"]

    def merge_more(n: int) -> None:  # merges one after the other, each into the previous entity
        nonlocal previous
        with owner_engine.begin() as c:
            for _ in range(n):
                previous = c.execute(
                    text(
                        "INSERT INTO knowledge_entity (tenant_id, scope, kind, canonical_key, merged_into) "
                        "VALUES (NULL, 'GENERIC', 'banking_concept', :key, :m) RETURNING entity_id"
                    ),
                    {"key": f"deep:{uuid.uuid4().hex}", "m": previous},
                ).scalar_one()

    export = f"/v1/packages/{pid}/versions/{semver}/export"
    merge_more(32)  # exactly the limit: every merged entity is checked
    assert a.call("GET", export, STEWARD_TOKEN)["signature"]
    merge_more(1)  # one beyond: the member is blocked
    detail = blocked(a, pid, semver)
    assert "LINEAGE_TOO_DEEP" in detail and "EVIDENCE_NOT_VISIBLE" not in detail
