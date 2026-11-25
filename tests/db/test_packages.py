"""Knowledge packages through the API: build, SemVer, publish, withdraw, authority, isolation, DB guards."""

import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from gnosis.config import Settings
from gnosis_api.app import create_app
from tests.db.conftest import World

pytestmark = [pytest.mark.db, pytest.mark.knowledge, pytest.mark.security]

SECRET = "test-secret-that-is-at-least-32-characters"
STEWARD = "knowledge_steward"


@pytest.fixture
def client(app_engine: Engine) -> Iterator[TestClient]:
    settings = Settings(jwt_hs256_secret=SECRET)  # type: ignore[arg-type]
    with TestClient(create_app(settings=settings, engine=app_engine)) as c:
        yield c


class Api:
    def __init__(self, client: TestClient, world: World) -> None:
        self.client = client
        self.w = world

    def token(
        self,
        sub: str,
        *,
        tenants: str = "A",
        roles: tuple[str, ...] = (STEWARD,),
        human: bool = True,
        shared: bool = False,
    ) -> str:
        ids = {"A": (self.w.code_a, self.w.tenant_a), "B": (self.w.code_b, self.w.tenant_b)}
        claims = {
            "sub": sub,
            "aud": "gnosislync",
            "iss": "gnosislync-dev",
            "exp": int(time.time()) + 300,
            "tenants": {ids[t][0]: str(ids[t][1]) for t in tenants},
            "roles": list(roles),
            "principal_type": "HUMAN" if human else "SERVICE",
            "gnosis_shared_write": shared,
        }
        return jwt.encode(claims, SECRET, algorithm="HS256")

    def call(
        self,
        method: str,
        path: str,
        tok: str,
        *,
        tenant: str | None = "A",
        role: str | None = STEWARD,
        body: Any = None,
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {tok}", "X-Gnosis-Purpose": "KNOWLEDGE_ADMIN"}
        if tenant:
            headers["X-Gnosis-Tenant"] = self.w.code_a if tenant == "A" else self.w.code_b
        if role:
            headers["X-Gnosis-Role"] = role
        response: httpx.Response = self.client.request(method, path, headers=headers, json=body)
        return response

    # -- knowledge helpers: OBSERVED, deterministic, NONE significance → auto-verified on submit
    def verified_field(self, key: str, *, tenant: str = "A", **version: Any) -> dict[str, Any]:
        env = self.w.env_a if tenant == "A" else self.w.env_b
        item = {
            "op": "CREATE",
            "scope": "SITE",
            "kind": "site_field",
            "canonical_key": key,
            "environment_id": str(env),
            "materiality": "DESCRIPTIVE",
            "version": {
                "status": "OBSERVED",
                "name": key,
                "verification_basis": "SOURCE_METADATA",
                **version,
            },
        }
        created: dict[str, Any] = self._propose_submit([item], tenant=tenant)["items"][0]
        return created

    def update(self, item: dict[str, Any], materiality: str, **version: Any) -> dict[str, Any]:
        body = {
            "op": "UPDATE",
            "entity_id": item["entity_id"],
            "base_version_id": item["version_id"],
            "materiality": materiality,
            "version": {
                "status": "OBSERVED",
                "name": item["name"],
                "verification_basis": "SOURCE_METADATA",
                **version,
            },
        }
        updated: dict[str, Any] = self._propose_submit([body])["items"][0]
        return updated

    def _propose_submit(
        self, items: list[dict[str, Any]], *, tenant: str | None = "A", target: str = "TENANT"
    ) -> dict[str, Any]:
        author = self.token("user:author", tenants="AB", roles=(), shared=target == "SHARED")
        cs = self.call(
            "POST", "/v1/change-sets", author, tenant=tenant, role=None,
            body={"title": "t", "target": target, "items": items},
        )  # fmt: skip
        assert cs.status_code == 201, cs.text
        cs_id = cs.json()["change_set_id"]
        sub = self.call("POST", f"/v1/change-sets/{cs_id}:submit", author, tenant=tenant, role=None)
        assert sub.status_code == 200, sub.text
        out: dict[str, Any] = sub.json()
        return out

    def site_package(self, tok: str, code: str = "BANK-A/T24/UAT") -> str:
        r = self.call(
            "POST", "/v1/packages", tok,
            body={"code": code, "scope": "SITE", "target": "TENANT", "environment_id": str(self.w.env_a)},
        )  # fmt: skip
        assert r.status_code == 201, r.text
        package_id: str = r.json()["package_id"]
        return package_id


@pytest.fixture
def api(client: TestClient, world: World) -> Api:
    return Api(client, world)


def key(label: str) -> str:
    return f"site:t24:{label}:{uuid.uuid4().hex[:8]}"


def test_site_package_lifecycle(api: Api, owner_engine: Engine) -> None:  # noqa: PLR0915 - one scenario
    steward = api.token("user:steward")
    pid = api.site_package(steward)
    assert api.call("POST", f"/v1/packages/{pid}/versions", steward).json()["gnosis_code"] == "EMPTY_PACKAGE"

    field = api.verified_field(key("BAL"))
    v1 = api.call("POST", f"/v1/packages/{pid}/versions", steward)
    assert v1.status_code == 201, v1.text
    body = v1.json()
    assert (body["semver"], body["status"]) == ("0.1.0", "VALIDATING")
    assert body["changes"]["level"] == "MINOR"
    assert body["changes"]["against"] is None
    assert [m["entity_id"] for m in body["members"]] == [field["entity_id"]]
    assert body["validation"]["passed"] is True
    # building again with the same knowledge returns the same pending build
    assert api.call("POST", f"/v1/packages/{pid}/versions", steward).json()["semver"] == "0.1.0"

    service = api.token("svc:pipeline", human=False)
    refused = api.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", service)
    assert (refused.status_code, refused.json()["gnosis_code"]) == (403, "HUMAN_PUBLICATION_REQUIRED")
    pub = api.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", steward)
    assert pub.status_code == 200, pub.text
    assert pub.json()["status"] == "PUBLISHED"
    assert pub.json()["published_by"] is not None
    again = api.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", steward)
    assert again.json()["gnosis_code"] == "VERSION_NOT_PUBLISHABLE"

    manifest = api.call("GET", f"/v1/packages/{pid}/versions/0.1.0/manifest", steward).json()
    assert manifest["intact"] is True
    assert manifest["manifest"]["members"][0]["version_id"] == field["version_id"]
    nothing = api.call("POST", f"/v1/packages/{pid}/versions", steward)
    assert (nothing.status_code, nothing.json()["gnosis_code"]) == (409, "NO_CHANGES")

    # descriptive edit → PATCH; superseded before publication by a FINANCIAL edit → MAJOR, PATCH discarded
    edited = api.update(field, "DESCRIPTIVE", definition="clarified")
    assert api.call("POST", f"/v1/packages/{pid}/versions", steward).json()["semver"] == "0.1.1"
    api.update(edited, "FINANCIAL", definition="now includes accrued interest")
    major = api.call("POST", f"/v1/packages/{pid}/versions", steward).json()
    assert (major["semver"], major["changes"]["level"]) == ("1.0.0", "MAJOR")
    assert major["changes"]["changed"][0]["materiality"] == "FINANCIAL"
    pkg = api.call("GET", f"/v1/packages/{pid}", steward).json()
    assert [(v["semver"], v["status"]) for v in pkg["versions"]] == [
        ("1.0.0", "VALIDATING"), ("0.1.1", "DISCARDED"), ("0.1.0", "PUBLISHED"),
    ]  # fmt: skip
    assert pkg["latest_published"] == "0.1.0"

    # knowledge changes after the build → stale; a new field after rebuild is MINOR on top of MAJOR
    api.verified_field(key("NEW"))
    stale = api.call("POST", f"/v1/packages/{pid}/versions/1.0.0:publish", steward)
    assert (stale.status_code, stale.json()["gnosis_code"]) == (409, "PACKAGE_STALE")
    rebuilt = api.call("POST", f"/v1/packages/{pid}/versions", steward).json()
    assert rebuilt["semver"] == "2.0.0"  # never reuses 1.0.0; MAJOR still applies against 0.1.0
    assert api.call("POST", f"/v1/packages/{pid}/versions/2.0.0:publish", steward).status_code == 200

    reason = {"reason": "wrong accrual basis reported by RIS"}
    not_pub = api.call("POST", f"/v1/packages/{pid}/versions/0.1.1:withdraw", steward, body=reason)
    assert not_pub.json()["gnosis_code"] == "VERSION_NOT_PUBLISHED"
    wd = api.call("POST", f"/v1/packages/{pid}/versions/2.0.0:withdraw", steward, body=reason)
    assert wd.status_code == 200, wd.text
    assert wd.json()["now_serving"] == "0.1.0"
    assert wd.json()["version"]["withdrawn_reason"] == reason["reason"]
    assert api.call("GET", f"/v1/packages/{pid}", steward).json()["latest_published"] == "0.1.0"

    with owner_engine.begin() as c:
        actions = c.execute(
            text("SELECT action FROM audit_event WHERE object_ref = :r ORDER BY seq"), {"r": f"package:{pid}"}
        ).scalars().all()  # fmt: skip
    assert actions == [
        "package.create", "package.build", "package.publish", "package.build", "package.discard",
        "package.build", "package.discard", "package.build", "package.publish", "package.withdraw",
    ]  # fmt: skip


def test_authority_is_required(api: Api) -> None:
    steward = api.token("user:steward")
    pid = api.site_package(steward)
    api.verified_field(key("AUTH"))
    no_role = api.call("POST", f"/v1/packages/{pid}/versions", api.token("user:x", roles=()))
    assert (no_role.status_code, no_role.json()["gnosis_code"]) == (403, "ROLE_NOT_GRANTED")
    lender = api.token("user:lender", roles=("lending_aa_specialist",))
    weak = api.call("POST", f"/v1/packages/{pid}/versions", lender, role="lending_aa_specialist")
    assert (weak.status_code, weak.json()["gnosis_code"]) == (403, "PACKAGE_AUTHORITY_INSUFFICIENT")
    missing_header = api.call("POST", f"/v1/packages/{pid}/versions", steward, role=None)
    assert missing_header.status_code == 422
    # a SERVICE principal (pipeline) may build but not publish
    built = api.call("POST", f"/v1/packages/{pid}/versions", api.token("svc:ci", human=False))
    assert built.status_code == 201


def test_packages_are_tenant_isolated(api: Api) -> None:
    pid = api.site_package(api.token("user:steward"))
    bea = api.token("user:bea", tenants="B")
    assert pid not in {
        p["package_id"] for p in api.call("GET", "/v1/packages", bea, tenant="B").json()["packages"]
    }
    assert api.call("GET", f"/v1/packages/{pid}", bea, tenant="B").status_code == 404
    assert api.call("POST", f"/v1/packages/{pid}/versions", bea, tenant="B").status_code == 404
    # Bank B cannot anchor a package to Bank A's environment
    r = api.call(
        "POST", "/v1/packages", bea, tenant="B",
        body={"code": "X", "scope": "SITE", "target": "TENANT", "environment_id": str(api.w.env_a)},
    )  # fmt: skip
    assert (r.status_code, r.json()["gnosis_code"]) == (404, "NOT_FOUND")
    # a consultant entitled to both banks, acting for Bank B, cannot either
    both = api.token("user:consultant", tenants="AB")
    r = api.call(
        "POST", "/v1/packages", both, tenant="B",
        body={"code": "X", "scope": "SITE", "target": "TENANT", "environment_id": str(api.w.env_a)},
    )  # fmt: skip
    assert r.status_code == 404


def test_definition_rules(api: Api) -> None:
    steward = api.token("user:steward")
    bad = api.call("POST", "/v1/packages", steward, body={"code": "X", "scope": "SITE", "target": "TENANT"})
    assert bad.status_code == 422
    generic_in_tenant = {"code": "x", "scope": "GENERIC", "target": "TENANT"}
    assert api.call("POST", "/v1/packages", steward, body=generic_in_tenant).status_code == 422
    product_missing = {"code": "x", "scope": "PRODUCT", "target": "SHARED"}
    assert api.call("POST", "/v1/packages", steward, body=product_missing).status_code == 422
    env_on_generic = {"code": "x", "scope": "GENERIC", "target": "SHARED", "environment_id": str(api.w.env_a)}
    assert api.call("POST", "/v1/packages", steward, body=env_on_generic).status_code == 422
    api.site_package(steward, code="DUP")
    dup = api.call(
        "POST", "/v1/packages", steward,
        body={"code": "DUP", "scope": "SITE", "target": "TENANT", "environment_id": str(api.w.env_a)},
    )  # fmt: skip
    assert (dup.status_code, dup.json()["gnosis_code"]) == (409, "PACKAGE_EXISTS")
    nowhere = api.call(
        "POST", "/v1/packages", api.token("user:s2", tenants="AB"), tenant=None,
        body={"code": "Y", "scope": "SITE", "target": "TENANT", "environment_id": str(api.w.env_a)},
    )  # fmt: skip
    assert nowhere.json()["gnosis_code"] == "TENANT_REQUIRED"
    unknown_product = {"code": "p", "scope": "PRODUCT", "target": "TENANT", "product_id": str(uuid.uuid4())}
    assert (
        api.call("POST", "/v1/packages", steward, body=unknown_product).json()["gnosis_code"] == "NOT_FOUND"
    )
    assert api.call("GET", f"/v1/packages/{uuid.uuid4()}", steward).status_code == 404
    pid = api.site_package(steward, code="EMPTY")
    assert api.call("GET", f"/v1/packages/{pid}/versions/9.9.9", steward).status_code == 404
    assert api.call("GET", f"/v1/packages/{pid}/versions/9.9.9/manifest", steward).status_code == 404
    assert api.call("GET", f"/v1/packages/{pid}/versions/latest", steward).status_code == 422
    assert api.call("POST", f"/v1/packages/{pid}/versions/9.9.9:publish", steward).status_code == 404


def test_shared_product_package_and_base_versions(api: Api, owner_engine: Engine) -> None:
    with owner_engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO entity_kind (kind, allowed_scopes, pack) VALUES "
                "('business_rule', '{SITE,PRODUCT}', 'site_core') ON CONFLICT DO NOTHING"
            )
        )
        product = c.execute(
            text(
                "SELECT i.product_id FROM environment e JOIN system_instance i USING (instance_id) "
                "WHERE e.environment_id = :e"
            ),
            {"e": api.w.env_a},
        ).scalar_one()
    code = f"temenos-transact-{uuid.uuid4().hex[:6]}"
    definition = {"code": code, "scope": "PRODUCT", "target": "SHARED", "product_id": str(product)}
    tenant_steward = api.token("user:steward")
    denied = api.call("POST", "/v1/packages", tenant_steward, body=definition)
    assert (denied.status_code, denied.json()["gnosis_code"]) == (403, "SHARED_WRITE_FORBIDDEN")
    svarm = api.token("user:svarm-steward", shared=True)
    created = api.call("POST", "/v1/packages", svarm, tenant=None, body=definition)
    assert created.status_code == 201, created.text
    gid = created.json()["package_id"]
    api._propose_submit(
        [{"op": "CREATE", "scope": "PRODUCT", "kind": "business_rule", "canonical_key": f"rule:{code}",
          "product_id": str(product), "materiality": "DESCRIPTIVE",
          "version": {"status": "OBSERVED", "name": "Accrual", "verification_basis": "SOURCE_METADATA"}}],
        tenant=None, target="SHARED",
    )  # fmt: skip
    # visible to tenants, but only shared writers may build it
    assert api.call("GET", f"/v1/packages/{gid}", tenant_steward).status_code == 200
    locked = api.call("POST", f"/v1/packages/{gid}/versions", tenant_steward)
    assert (locked.status_code, locked.json()["gnosis_code"]) == (403, "SHARED_WRITE_FORBIDDEN")
    assert api.call("POST", f"/v1/packages/{gid}/versions", svarm, tenant=None).json()["semver"] == "0.1.0"
    assert (
        api.call("POST", f"/v1/packages/{gid}/versions/0.1.0:publish", svarm, tenant=None).status_code == 200
    )

    pid = api.site_package(tenant_steward, code="WITH-BASE")
    api.verified_field(key("BASE"))
    site = api.call("POST", f"/v1/packages/{pid}/versions", tenant_steward).json()
    assert site["base_versions"][code] == "0.1.0@R22"
    listed = api.call("GET", "/v1/packages", tenant_steward).json()["packages"]
    assert {p["package_id"]: p["latest_published"] for p in listed}[gid] == "0.1.0"


def test_validation_failure_and_pending_warning(api: Api) -> None:
    steward = api.token("user:steward")
    pid = api.site_package(steward)
    api.verified_field(key("FUTURE"), release_from=30)  # environment runs release ordinal 22
    failed = api.call("POST", f"/v1/packages/{pid}/versions", steward).json()
    assert failed["status"] == "VALIDATION_FAILED"
    check = failed["validation"]["checks"][0]
    assert (check["check"], check["passed"]) == ("RELEASE_APPLICABLE", False)
    blocked = api.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", steward)
    assert blocked.json()["gnosis_code"] == "VERSION_NOT_PUBLISHABLE"

    pid2 = api.site_package(steward, code="PENDING")
    retry = api.call("POST", f"/v1/packages/{pid}/versions", steward)  # failed builds stay final
    assert retry.json()["semver"] == "0.2.0"
    field = api.verified_field(key("OK"))
    api._propose_submit(
        [{"op": "UPDATE", "entity_id": field["entity_id"], "base_version_id": field["version_id"],
          "materiality": "SEMANTIC",
          "version": {"name": "x", "verification_basis": "AI_INFERRED", "epistemic_class": "INTERPRETATION"}}]
    )  # fmt: skip
    built = api.call("POST", f"/v1/packages/{pid2}/versions", steward).json()
    warning = built["validation"]["warnings"][0]
    assert warning["warning"] == "PENDING_REVIEW"
    assert field["canonical_key"] in warning["items"]


def test_database_guards_make_versions_immutable(api: Api, owner_engine: Engine) -> None:
    steward = api.token("user:steward")
    pid = api.site_package(steward)
    api.verified_field(key("IMM"))
    api.call("POST", f"/v1/packages/{pid}/versions", steward)
    api.call("POST", f"/v1/packages/{pid}/versions/0.1.0:publish", steward)
    attacks = [
        "UPDATE package_version SET semver = '9.9.9' WHERE package_id = :p",
        "UPDATE package_version SET status = 'VALIDATING' WHERE package_id = :p",
        "UPDATE package_version SET manifest_sha256 = NULL WHERE package_id = :p",
        "UPDATE package_version SET published_at = now() - interval '1 day' WHERE package_id = :p",
        "UPDATE package_version SET changes = '{}' WHERE package_id = :p",
        "UPDATE package_member SET tenant_id = NULL WHERE package_version_id IN "
        "(SELECT package_version_id FROM package_version WHERE package_id = :p)",
        "DELETE FROM package_member WHERE package_version_id IN "
        "(SELECT package_version_id FROM package_version WHERE package_id = :p)",
        "INSERT INTO package_member (package_version_id, tenant_id, entity_version_id) "
        "SELECT package_version_id, tenant_id, :other FROM package_version WHERE package_id = :p",
        "INSERT INTO package_version (package_id, tenant_id, semver, status, manifest_sha256, published_by, "
        "published_at) SELECT package_id, tenant_id, '5.0.0', 'PUBLISHED', '\\x00', gen_random_uuid(), now() "
        "FROM knowledge_package WHERE package_id = :p",
        "UPDATE knowledge_package SET code = 'renamed' WHERE package_id = :p",
        "UPDATE package_version SET status = 'WITHDRAWN', withdrawn_by = gen_random_uuid(), "
        "withdrawn_at = now() WHERE package_id = :p",
    ]
    for sql in attacks:
        with pytest.raises(DBAPIError), owner_engine.begin() as c:
            c.execute(text(sql), {"p": pid, "other": api.w.version_a})
    with owner_engine.begin() as c:  # a withdrawn version is final
        c.execute(
            text(
                "UPDATE package_version SET status = 'WITHDRAWN', withdrawn_by = gen_random_uuid(), "
                "withdrawn_at = now(), withdrawn_reason = 'test' WHERE package_id = :p"
            ),
            {"p": pid},
        )
    with pytest.raises(DBAPIError), owner_engine.begin() as c:
        c.execute(
            text("UPDATE package_version SET withdrawn_reason = 'edited' WHERE package_id = :p"), {"p": pid}
        )
    with owner_engine.begin() as c:
        c.execute(text("UPDATE knowledge_package SET title = 'retitled' WHERE package_id = :p"), {"p": pid})
