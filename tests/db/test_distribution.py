"""Distribution between instances: policy gate, signed export, central export, import into a second instance."""

from __future__ import annotations

import base64
import copy
import json
import secrets
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from gnosis.config import Settings
from gnosis.context.db import tenant_transaction
from gnosis.review import distribution as dist
from gnosis.review.packages import PackageError, manifest_sha256
from gnosis_api.app import create_app
from tests.db.conftest import World, ctx_for

pytestmark = [pytest.mark.db, pytest.mark.security]

SECRET = "test-secret-that-is-at-least-32-characters"
STEWARD, SENIOR = "knowledge_steward", "senior_knowledge_reviewer"
TEMENOS, INTERNAL_ONLY = "0c6b1a3e-1d2f-4c5b-9a8e-000000000005", "0c6b1a3e-1d2f-4c5b-9a8e-000000000001"
SEED = base64.b64encode(secrets.token_bytes(32)).decode()
SIGNER = dist.Signer.from_seed("svarm", SEED)


def token(sub: str, *, tenants: dict[str, Any] | None = None, roles: tuple[str, ...] = (), human: bool = True,
          shared: bool = False, admin: bool = False) -> str:  # fmt: skip
    claims = {
        "sub": sub, "aud": "gnosislync", "iss": "gnosislync-dev", "exp": int(time.time()) + 600,
        "tenants": {k: str(v) for k, v in (tenants or {}).items()}, "roles": list(roles),
        "principal_type": "HUMAN" if human else "SERVICE", "gnosis_shared_write": shared, "gnosis_admin": admin,
    }  # fmt: skip
    return jwt.encode(claims, SECRET, algorithm="HS256")


class Api:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def call(self, method: str, path: str, tok: str, *, status: int = 200, tenant: str | None = None,
             role: str | None = None, body: Any = None, purpose: str = "KNOWLEDGE_ADMIN") -> Any:  # fmt: skip
        headers = {"Authorization": f"Bearer {tok}", "X-Gnosis-Purpose": purpose}
        if tenant:
            headers["X-Gnosis-Tenant"] = tenant
        if role:
            headers["X-Gnosis-Role"] = role
        r: httpx.Response = self.client.request(method, path, headers=headers, json=body)
        assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text}"
        return r.json()


def app(engine: Engine, **settings: Any) -> TestClient:
    return TestClient(create_app(settings=Settings(jwt_hs256_secret=SECRET, **settings), engine=engine))  # type: ignore[arg-type]


@pytest.fixture
def instances(app_engine: Engine, second_instance: Engine) -> Iterator[dict[str, Api]]:
    trusted = json.dumps({"svarm": SIGNER.describe()["public_key"]})
    with (
        app(app_engine, signing_key=SEED, publisher_name="svarm") as a,
        app(second_instance, trusted_publishers=trusted) as b,
        app(app_engine) as unsigned,
    ):
        yield {"a": Api(a), "b": Api(b), "unsigned": Api(unsigned)}


STEWARD_TOKEN = token("user:svarm-steward", roles=(STEWARD,), shared=True, admin=True)
REVIEWER_TOKEN = token("user:svarm-reviewer", roles=(SENIOR,), shared=True)


def product(*owners: Engine | str) -> tuple[str, list[str]]:
    code = f"TT_{uuid.uuid4().hex[:8].upper()}"
    ids = []
    for owner in owners:
        eng = create_engine(owner) if isinstance(owner, str) else owner
        with eng.begin() as c:
            ids.append(
                str(
                    c.execute(
                        text(
                            "INSERT INTO product (code, vendor, pack_module) VALUES (:c, 'Temenos', 'x') "
                            "RETURNING product_id"
                        ),
                        {"c": code},
                    ).scalar_one()
                )
            )
        if isinstance(owner, str):
            eng.dispose()
    return code, ids


def verified_shared(
    api: Api, product_id: str, name: str, kind: str = "glossary_term", **version: Any
) -> dict[str, Any]:
    """Shared PRODUCT knowledge, auto-verified (OBSERVED metadata fact of no financial significance)."""
    item = {
        "op": "CREATE", "scope": "PRODUCT", "kind": kind, "product_id": product_id,
        "canonical_key": f"glossary:{name.lower().replace(' ', '-')}:{uuid.uuid4().hex[:6]}", "materiality": "DESCRIPTIVE",
        "version": {"status": "OBSERVED", "name": name, "definition": f"{name} explained",
                    "verification_basis": "SOURCE_METADATA", **version},
    }  # fmt: skip
    cs = api.call(
        "POST",
        "/v1/change-sets",
        STEWARD_TOKEN,
        status=201,
        body={"title": name, "target": "SHARED", "items": [item]},
    )
    sub = api.call("POST", f"/v1/change-sets/{cs['change_set_id']}:submit", STEWARD_TOKEN)
    created: dict[str, Any] = sub["items"][0]
    assert created["status"] == "VERIFIED"
    return created


def add_evidence(
    owner: Engine, version_id: str, licence: str, origin: Any = None, tenant: Any = None
) -> None:
    with owner.begin() as c:
        art = c.execute(
            text(
                "INSERT INTO source_artifact (tenant_id, scope, artifact_type, title, object_key, sha256, licence_id, "
                "classification, uploaded_by) VALUES (CAST(:t AS uuid), CASE WHEN CAST(:t AS uuid) IS NULL THEN 'PRODUCT' ELSE 'SITE' END, "
                "'TEST', 't', 'file://objects/x', sha256(gen_random_uuid()::text::bytea), :l, 'INTERNAL', "
                "gen_random_uuid()) RETURNING artifact_id"
            ),
            {"t": tenant, "l": licence},
        ).scalar_one()
        ev = c.execute(
            text(
                "INSERT INTO evidence (tenant_id, artifact_id, locator, excerpt_sha256, extracted_by) "
                "VALUES (:t, :a, CAST(:loc AS jsonb), sha256('x'::bytea), 'test') RETURNING evidence_id"
            ),
            {"t": tenant, "a": art, "loc": json.dumps({"origin_tenant": str(origin)} if origin else {})},
        ).scalar_one()
        c.execute(
            text(
                "INSERT INTO evidence_link (tenant_id, entity_version_id, evidence_id, stance) "
                "VALUES (NULL, :v, :e, 'SUPPORTS')"
            ),
            {"v": version_id, "e": ev},
        )


def published(api: Api, product_id: str, code: str | None = None) -> tuple[str, str]:
    code = code or f"svarm/pkg-{uuid.uuid4().hex[:8]}"
    body = {"code": code, "scope": "PRODUCT", "target": "SHARED", "product_id": product_id}
    pid = api.call("POST", "/v1/packages", STEWARD_TOKEN, status=201, role=STEWARD, body=body)["package_id"]
    semver = api.call("POST", f"/v1/packages/{pid}/versions", STEWARD_TOKEN, status=201, role=STEWARD)[
        "semver"
    ]
    api.call("POST", f"/v1/packages/{pid}/versions/{semver}:publish", STEWARD_TOKEN, role=STEWARD)
    return pid, semver


def blocked(api: Api, pid: str, semver: str, tok: str = STEWARD_TOKEN, tenant: str | None = None) -> str:
    r = api.call("GET", f"/v1/packages/{pid}/versions/{semver}/export", tok, status=409, tenant=tenant)
    assert r["gnosis_code"] == "DISTRIBUTION_BLOCKED"
    detail: str = r["detail"]
    return detail


# ---------------------------------------------------------------------------------------------- tests
def test_export_import_review_and_central_mode(  # noqa: PLR0915 - one end-to-end scenario
    instances: dict[str, Api], owner_engine: Engine, second_owner_url: str, second_instance: Engine
) -> None:
    a, b = instances["a"], instances["b"]
    pcode, (prod_a, _) = product(owner_engine, second_owner_url)
    verified_shared(a, prod_a, "Value date")
    code = f"svarm/transact-{uuid.uuid4().hex[:6]}"
    body = {"code": code, "scope": "PRODUCT", "target": "SHARED", "product_id": prod_a}
    pid = a.call("POST", "/v1/packages", STEWARD_TOKEN, status=201, role=STEWARD, body=body)["package_id"]
    a.call("POST", f"/v1/packages/{pid}/versions", STEWARD_TOKEN, status=201, role=STEWARD)
    assert "NOT_PUBLISHED" in blocked(a, pid, "0.1.0")
    a.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", STEWARD_TOKEN, role=STEWARD)
    a.call("GET", f"/v1/packages/{pid}/versions/9.9.9/export", STEWARD_TOKEN, status=404)
    a.call("GET", f"/v1/packages/{uuid.uuid4()}/versions/0.1.0/export", STEWARD_TOKEN, status=404)

    bundle = a.call("GET", f"/v1/packages/{pid}/versions/0.1.0/export", STEWARD_TOKEN)
    assert bundle["format"] == "gnosis.bundle/1" and bundle["signature"] and bundle["product_code"] == pcode
    assert bundle["key_id"] == SIGNER.key_id and [i["name"] for i in bundle["items"]] == ["Value date"]
    unsigned = instances["unsigned"]
    assert (
        unsigned.call("GET", f"/v1/packages/{pid}/versions/0.1.0/export", STEWARD_TOKEN, status=503)[
            "gnosis_code"
        ]
        == "SIGNING_NOT_CONFIGURED"
    )
    assert unsigned.call("GET", "/v1/distribution/publisher", STEWARD_TOKEN)["signing"] is None
    assert a.call("GET", "/v1/distribution/publisher", STEWARD_TOKEN)["signing"]["key_id"] == SIGNER.key_id
    assert b.call("GET", "/v1/distribution/publisher", STEWARD_TOKEN)["trusted"] == [
        {"publisher": "svarm", "key_ids": [SIGNER.key_id]}
    ]

    # central mode: a client's service token fetches the latest published version by code
    service = token("svc:client-b", human=False)
    central = a.call("GET", f"/v1/packages/by-code/{code}/latest/export", service, purpose="REPORTING")
    assert central["package"]["semver"] == "0.1.0" and central["items"] == bundle["items"]
    a.call("GET", "/v1/packages/by-code/no/such/latest/export", service, status=404, purpose="REPORTING")

    # import into the client instance: drafts for normal review, never verified directly
    b.call("POST", "/v1/package-imports", token("user:b-author"), status=403, body=bundle)
    importer = token("user:b-admin", roles=(STEWARD,), shared=True, admin=True)
    imported = b.call("POST", "/v1/package-imports", importer, status=201, body=bundle)
    assert (imported["drafts"], imported["unchanged"]) == (1, 0)
    again = b.call("POST", "/v1/package-imports", importer, status=201, body=bundle)
    assert (again["drafts"], again["unchanged"]) == (0, 1)  # already waiting in the inbox
    listed = b.call("GET", "/v1/package-imports", importer)["imports"]
    assert {i["batch_ref"] for i in listed} >= {imported["batch_ref"]}
    drafts = b.call("GET", f"/v1/drafts?source=PACKAGE&batch_ref={imported['batch_ref']}", importer)["drafts"]
    assert drafts[0]["tenant_id"] is None and drafts[0]["proposal"]["status"] == "CANDIDATE"
    assert drafts[0]["proposal"]["product_id"] != prod_a  # resolved to the client's own product id
    sent = b.call("POST", "/v1/drafts:send", importer, body={"draft_ids": imported["draft_ids"]})
    cs_id = sent["change_sets"][0]["change_set_id"]
    assert sent["change_sets"][0]["status"] == "IN_REVIEW"
    item = b.call("GET", f"/v1/change-sets/{cs_id}", importer)["items"][0]
    decision = {
        "decisions": [{"change_item_id": item["change_item_id"], "decision": "APPROVE", "rationale": "ok"}]
    }
    importer_reviewer = token("user:b-admin", roles=(SENIOR,), shared=True)
    b.call(
        "POST",
        f"/v1/change-sets/{cs_id}/decisions",
        importer_reviewer,
        status=403,
        role=SENIOR,
        body=decision,
    )
    reviewer = token("user:b-reviewer", roles=(SENIOR,), shared=True)
    done = b.call("POST", f"/v1/change-sets/{cs_id}/decisions", reviewer, role=SENIOR, body=decision)
    assert done["results"][0]["status"] == "VERIFIED"
    third = b.call("POST", "/v1/package-imports", importer, status=201, body=bundle)
    assert (third["drafts"], third["unchanged"]) == (0, 1)  # identical to verified knowledge
    assert "downgrade" not in third
    # an older version than one imported before is still accepted (and reviewed) but flagged
    manifest = {**bundle["manifest"], "semver": "0.0.9"}
    older = dist.sign(
        {**bundle, "package": {**bundle["package"], "semver": "0.0.9"}, "manifest": manifest,
         "manifest_sha256": manifest_sha256(manifest).hex()},
        SIGNER,
    )  # fmt: skip
    replay = b.call("POST", "/v1/package-imports", importer, status=201, body=older)
    assert replay["downgrade"] is True and "older than 0.1.0" in replay["warning"]

    # tampered, untrusted, unknown product, invalid trust configuration
    tampered = copy.deepcopy(bundle)
    tampered["items"][0]["definition"] = "Something else"
    assert (
        b.call("POST", "/v1/package-imports", importer, status=422, body=tampered)["gnosis_code"]
        == "BAD_SIGNATURE"
    )
    stranger = dist.Signer.from_seed("svarm", base64.b64encode(secrets.token_bytes(32)).decode())
    forged = dist.sign({**bundle, "key_id": stranger.key_id}, stranger)
    assert (
        b.call("POST", "/v1/package-imports", importer, status=403, body=forged)["gnosis_code"]
        == "UNTRUSTED_PUBLISHER"
    )
    unknown = dist.sign({**bundle, "product_code": "NOT_HERE"}, SIGNER)
    assert (
        b.call("POST", "/v1/package-imports", importer, status=404, body=unknown)["gnosis_code"]
        == "NOT_FOUND"
    )
    with app(second_instance, trusted_publishers="not json") as broken:
        Api(broken).call("POST", "/v1/package-imports", importer, status=503, body=bundle)
    with pytest.raises(PackageError) as exc, tenant_transaction(second_instance, ctx_for()) as conn:
        dist.import_bundle(conn, ctx_for(), bundle, {"svarm": [SIGNER.describe()["public_key"]]})
    assert exc.value.code == "SHARED_WRITE_FORBIDDEN"


def test_policy_blocks_sensitive_internal_and_unlicensed_content(
    instances: dict[str, Api], owner_engine: Engine, world: World
) -> None:
    a = instances["a"]
    _, (prod,) = product(owner_engine)
    verified_shared(a, prod, "Confidential term", sensitivity="CONFIDENTIAL")
    internal = verified_shared(a, prod, "Internal term")
    add_evidence(owner_engine, internal["version_id"], INTERNAL_ONLY)
    temenos = verified_shared(a, prod, "Client field")
    add_evidence(owner_engine, temenos["version_id"], TEMENOS, origin=world.tenant_a)
    pid, semver = published(a, prod)
    detail = blocked(a, pid, semver)
    assert "SENSITIVITY" in detail and "INTERNAL_ONLY_EVIDENCE" in detail and "LICENCE_NOT_CLEARED" in detail


def test_policy_honours_client_licence_override(
    instances: dict[str, Api], owner_engine: Engine, world: World
) -> None:
    a = instances["a"]
    _, (prod,) = product(owner_engine)
    item = verified_shared(a, prod, "Field from client A")
    add_evidence(owner_engine, item["version_id"], TEMENOS, origin=world.tenant_a)
    pid, semver = published(a, prod)
    assert "LICENCE_NOT_CLEARED" in blocked(a, pid, semver)
    admin = token("user:svarm-admin", shared=True, admin=True)
    path = f"/v1/admin/licences/{TEMENOS}/tenants/{world.tenant_a}"
    a.call("PUT", path, admin, body={"cross_client_reuse": True})
    try:
        assert a.call("GET", f"/v1/packages/{pid}/versions/{semver}/export", STEWARD_TOKEN)["signature"]
        # an override can also tighten the terms for one client
        a.call("PUT", path, admin, body={"cross_client_reuse": True, "disclosure_policy": "INTERNAL_ONLY"})
        assert "INTERNAL_ONLY_EVIDENCE" in blocked(a, pid, semver)
    finally:
        a.call("DELETE", path, admin)
    assert "LICENCE_NOT_CLEARED" in blocked(a, pid, semver)
    # tenant-owned evidence is resolved for its own tenant; unseen evidence fails closed
    other = verified_shared(a, prod, "Tenant evidence")
    add_evidence(owner_engine, other["version_id"], TEMENOS, tenant=world.tenant_b)
    pid2, semver2 = published(a, prod)
    assert "EVIDENCE_NOT_VISIBLE" in blocked(a, pid2, semver2)
    entitled = token("user:svarm-steward", tenants={world.code_a: world.tenant_a, world.code_b: world.tenant_b},
                     roles=(STEWARD,), shared=True)  # fmt: skip
    assert blocked(a, pid2, semver2, entitled).count("LICENCE_NOT_CLEARED") == 2
    path_b = f"/v1/admin/licences/{TEMENOS}/tenants/{world.tenant_b}"
    a.call("PUT", path_b, admin, body={"cross_client_reuse": True})
    try:
        assert (
            blocked(a, pid2, semver2, entitled).count("LICENCE_NOT_CLEARED") == 1
        )  # client A's stays blocked
    finally:
        a.call("DELETE", path_b, admin)


def test_tenant_owned_and_site_packages_never_leave(instances: dict[str, Api], world: World) -> None:
    a = instances["a"]
    steward = token("user:bank-steward", tenants={world.code_a: world.tenant_a}, roles=(STEWARD,))
    item = {
        "op": "CREATE", "scope": "SITE", "kind": "site_field", "canonical_key": f"site:x:{uuid.uuid4().hex[:6]}",
        "environment_id": str(world.env_a), "materiality": "DESCRIPTIVE",
        "version": {"status": "OBSERVED", "name": "F", "verification_basis": "SOURCE_METADATA"},
    }  # fmt: skip
    cs = a.call("POST", "/v1/change-sets", steward, status=201, tenant=world.code_a,
                body={"title": "t", "target": "TENANT", "items": [item]})  # fmt: skip
    a.call("POST", f"/v1/change-sets/{cs['change_set_id']}:submit", steward, tenant=world.code_a)
    body = {
        "code": f"BANK/{uuid.uuid4().hex[:6]}",
        "scope": "SITE",
        "target": "TENANT",
        "environment_id": str(world.env_a),
    }
    pid = a.call("POST", "/v1/packages", steward, status=201, tenant=world.code_a, role=STEWARD, body=body)[
        "package_id"
    ]
    semver = a.call(
        "POST", f"/v1/packages/{pid}/versions", steward, status=201, tenant=world.code_a, role=STEWARD
    )["semver"]
    a.call(
        "POST", f"/v1/packages/{pid}/versions/{semver}:publish", steward, tenant=world.code_a, role=STEWARD
    )
    detail = blocked(a, pid, semver, steward, tenant=world.code_a)
    assert "NOT_SHARED" in detail and "SCOPE" in detail


def update_shared(api: Api, item: dict[str, Any], name: str) -> dict[str, Any]:
    """A later version made by a normal change set (it carries no evidence of its own)."""
    body = {
        "op": "UPDATE", "entity_id": item["entity_id"], "base_version_id": item["version_id"], "materiality": "DESCRIPTIVE",
        "version": {"status": "OBSERVED", "name": name, "definition": "edited", "verification_basis": "SOURCE_METADATA"},
    }  # fmt: skip
    cs = api.call(
        "POST",
        "/v1/change-sets",
        STEWARD_TOKEN,
        status=201,
        body={"title": name, "target": "SHARED", "items": [body]},
    )
    updated: dict[str, Any] = api.call(
        "POST", f"/v1/change-sets/{cs['change_set_id']}:submit", STEWARD_TOKEN
    )["items"][0]
    assert updated["status"] == "VERIFIED"
    return updated


def test_licence_lineage_covers_every_version_and_transact_kinds(
    instances: dict[str, Api], owner_engine: Engine, world: World
) -> None:
    a = instances["a"]
    _, (prod,) = product(owner_engine)
    shared = verified_shared(a, prod, "ACCOUNT>CATEGORY", kind="t24_field")
    add_evidence(owner_engine, shared["version_id"], TEMENOS, origin=world.tenant_a)
    update_shared(a, shared, "ACCOUNT>CATEGORY (edited)")  # v2 has no evidence link
    pid, semver = published(a, prod)
    detail = blocked(a, pid, semver)
    assert "LICENCE_NOT_CLEARED" in detail and "lineage" not in detail  # v1's Temenos evidence still applies

    _, (prod2,) = product(owner_engine)
    verified_shared(a, prod2, "ACCOUNT>SECTOR", kind="t24_field")  # entered by hand: no evidence at all
    pid2, semver2 = published(a, prod2)
    assert "without licence lineage" in blocked(a, pid2, semver2)
    admin = token("user:svarm-admin", shared=True, admin=True)
    a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": True})
    try:
        assert a.call("GET", f"/v1/packages/{pid2}/versions/{semver2}/export", STEWARD_TOKEN)["signature"]
    finally:
        a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": False})


def test_central_export_resolves_overrides_whoever_asks(
    instances: dict[str, Api], owner_engine: Engine, world: World
) -> None:
    a = instances["a"]
    _, (prod,) = product(owner_engine)
    item = verified_shared(a, prod, "Client A field")
    add_evidence(owner_engine, item["version_id"], TEMENOS, origin=world.tenant_a)
    code = f"svarm/central-{uuid.uuid4().hex[:6]}"
    published(a, prod, code)
    service_b = token(
        "svc:client-b", tenants={world.code_b: world.tenant_b}, human=False
    )  # cannot read A's rows
    path = f"/v1/packages/by-code/{code}/latest/export"
    admin = token("user:svarm-admin", shared=True, admin=True)
    override = f"/v1/admin/licences/{TEMENOS}/tenants/{world.tenant_a}"
    try:
        # global cleared, client A tightened: blocked for every caller
        a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": True})
        a.call("PUT", override, admin, body={"cross_client_reuse": False})
        r = a.call("GET", path, service_b, status=409, purpose="REPORTING")
        assert r["gnosis_code"] == "DISTRIBUTION_BLOCKED" and "LICENCE_NOT_CLEARED" in r["detail"]
        # global not cleared, client A loosened: allowed, also for a caller that cannot see A's override
        a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": False})
        a.call("PUT", override, admin, body={"cross_client_reuse": True})
        assert a.call("GET", path, service_b, purpose="REPORTING")["signature"]
    finally:
        a.call("PATCH", f"/v1/admin/licences/{TEMENOS}", admin, body={"cross_client_reuse": False})
        a.call("DELETE", override, admin)
