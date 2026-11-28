"""End-to-end product flows through the API: local accounts, organisations, capture (widgets, chat,
documents, discovery), the inbox, review and the knowledge base."""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from gnosis.accounts import NewUser, bootstrap_admin, create_user
from gnosis.config import Settings
from gnosis.context.db import tenant_transaction
from gnosis.ingestion.extract import Candidate
from gnosis.ingestion.llm import ChatResult
from gnosis_api.app import create_app
from tests.db.conftest import ctx_for

pytestmark = [pytest.mark.db]

SECRET = "test-secret-that-is-at-least-32-characters"
PASSWORD = "correct-horse-battery"
ROLES_DIR = Path(__file__).resolve().parents[2] / "roles"


class FakeAssistant:
    def __init__(self) -> None:
        self.calls = 0

    def extract(self, text_: str, title: str) -> list[Candidate]:
        self.calls += 1
        return [Candidate("glossary_term", "AI term", "Found by the assistant", "AI term")]

    def chat(self, history: Any, context: str) -> ChatResult:
        self.calls += 1
        return ChatResult("Captured it.", [Candidate("business_rule", "AI rule", "Must be so.", "x")])


@pytest.fixture
def env(app_engine: Engine, tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = Settings(
        jwt_hs256_secret=SECRET,  # type: ignore[arg-type]
        data_dir=tmp_path,
        secret_key="a-test-secret-key-for-sources-0123456789",  # type: ignore[arg-type]
        roles_dir=ROLES_DIR,
    )
    sfx = uuid.uuid4().hex[:6]
    with tenant_transaction(app_engine, ctx_for(shared_write=True, subject="system:test")) as conn:
        known = frozenset(p.stem for p in ROLES_DIR.glob("*.yaml"))
        for name, roles, admin in (
            (f"adm{sfx}", ["knowledge_steward", "senior_knowledge_reviewer"], True),
            (f"auth{sfx}", [], False),
            (f"rev{sfx}", ["knowledge_reviewer"], False),
            (f"sen{sfx}", ["senior_knowledge_reviewer"], False),
        ):
            create_user(
                conn,
                NewUser(username=name, display_name=name, password=PASSWORD, roles=roles, is_admin=admin),
                known,
            )
        create_user(
            conn,
            NewUser(username=f"svc{sfx}", display_name="svc", password=PASSWORD, human=False),
            known,
        )
    assistant = FakeAssistant()
    with (
        TestClient(create_app(settings=settings, engine=app_engine)) as plain,
        TestClient(create_app(settings=settings, engine=app_engine, assistant=assistant)) as ai,
    ):
        yield {"client": plain, "ai": ai, "sfx": sfx, "assistant": assistant}


class Api:
    def __init__(self, client: TestClient, token: str, tenant: str | None = None) -> None:
        self.client, self.token, self.tenant = client, token, tenant

    def call(
        self, method: str, path: str, *, status: int | tuple[int, ...] = (200, 201, 204), role: str | None = None,
        purpose: str = "KNOWLEDGE_ADMIN", **kw: Any,
    ) -> Any:  # fmt: skip
        headers = {"Authorization": f"Bearer {self.token}", "X-Gnosis-Purpose": purpose}
        if self.tenant:
            headers["X-Gnosis-Tenant"] = self.tenant
        if role:
            headers["X-Gnosis-Role"] = role
        r: httpx.Response = self.client.request(method, path, headers=headers, **kw)
        expected = (status,) if isinstance(status, int) else status
        assert r.status_code in expected, f"{method} {path}: {r.status_code} {r.text}"
        return r.json() if r.content else None


def login(client: TestClient, username: str, password: str = PASSWORD) -> str:
    r = client.post("/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    token: str = r.json()["token"]
    return token


def setup_org(e: dict[str, Any]) -> dict[str, Any]:
    c, sfx = e["client"], e["sfx"]
    admin = Api(c, login(c, f"adm{sfx}"))
    code = f"BANK{sfx}".upper()
    tid = admin.call("POST", "/v1/tenants", json={"code": code, "name": "Test bank"})["tenant_id"]
    admin.call("POST", "/v1/tenants", json={"code": code, "name": "again"}, status=409)
    admin.token = admin.call("POST", "/v1/auth/refresh")["token"]
    admin.tenant = code
    site = admin.call("POST", "/v1/sites", json={"code": "HQ", "name": "HQ"})["site_id"]
    inst = admin.call(
        "POST", "/v1/instances", json={"site_id": site, "product_code": "TEMENOS_TRANSACT", "code": "T24"}
    )["instance_id"]
    admin.call(
        "POST", "/v1/instances", json={"site_id": site, "product_code": "NOPE", "code": "X"}, status=404
    )
    environment = admin.call(
        "POST",
        "/v1/environments",
        json={"instance_id": inst, "code": "PROD", "env_class": "PRODUCTION", "release_code": "R24"},
    )["environment_id"]
    admin.call(
        "POST",
        "/v1/environments",
        json={"instance_id": inst, "code": "UAT", "env_class": "UAT", "release_code": "R99"},
        status=404,
    )
    users = {u["username"]: u for u in admin.call("GET", "/v1/admin/users")["users"]}
    for name in (f"auth{sfx}", f"rev{sfx}", f"sen{sfx}", f"svc{sfx}"):
        admin.call("PATCH", f"/v1/admin/users/{users[name]['user_id']}", json={"tenant_ids": [tid]})
    tokens = {n: login(c, f"{n}{sfx}") for n in ("auth", "rev", "sen")}
    return {
        "admin": admin,
        "code": code,
        "tenant_id": tid,
        "env": environment,
        "users": users,
        **{n: Api(c, t, code) for n, t in tokens.items()},
    }


def item(kind: str, name: str, environment: str, **extra: Any) -> dict[str, Any]:
    return {"content": {"kind": kind, "scope": "SITE", "environment_id": environment, "name": name, **extra}}


# ---------------------------------------------------------------------------------------------- accounts
def test_login_profile_password_and_revocation(env: dict[str, Any]) -> None:
    c, sfx = env["client"], env["sfx"]
    assert (
        c.post("/v1/auth/login", json={"username": f"auth{sfx}", "password": "wrong-password"}).status_code
        == 401
    )
    assert (
        c.post("/v1/auth/login", json={"username": "nobody-here", "password": "whatever-1"}).status_code
        == 401
    )
    r = c.post("/v1/auth/login", json={"username": f"svc{sfx}", "password": PASSWORD})
    assert r.json()["gnosis_code"] == "INTERACTIVE_LOGIN_FORBIDDEN"
    me = Api(c, login(c, f"rev{sfx}"))
    profile = me.call("GET", "/v1/auth/me")
    assert profile["roles"][0]["id"] == "knowledge_reviewer"
    assert profile["is_admin"] is False
    me.call("GET", "/v1/admin/users", status=403)
    me.call(
        "POST",
        "/v1/auth/password",
        json={"current_password": "nope-nope-nope", "new_password": "x" * 12},
        status=400,
    )
    me.call(
        "POST", "/v1/auth/password", json={"current_password": PASSWORD, "new_password": "brand-new-password"}
    )
    me.call("GET", "/v1/auth/me", status=401)  # password change revokes existing tokens
    login(c, f"rev{sfx}", "brand-new-password")


def test_admin_user_management(env: dict[str, Any]) -> None:
    c, sfx = env["client"], env["sfx"]
    admin = Api(c, login(c, f"adm{sfx}"))
    roles = admin.call("GET", "/v1/admin/roles")["roles"]
    assert {"knowledge_reviewer", "senior_knowledge_reviewer"} <= {r["id"] for r in roles}
    new = admin.call(
        "POST", "/v1/admin/users",
        json={"username": f"new{sfx}", "display_name": "New", "password": PASSWORD, "roles": ["knowledge_reviewer"]},
    )  # fmt: skip
    admin.call(
        "POST",
        "/v1/admin/users",
        json={"username": f"new{sfx}", "display_name": "x", "password": PASSWORD},
        status=409,
    )
    admin.call(
        "POST", "/v1/admin/users", json={"username": f"x{sfx}", "display_name": "x", "password": PASSWORD, "roles": ["god"]},
        status=422,
    )  # fmt: skip
    tok = login(c, f"new{sfx}")
    admin.call("PATCH", f"/v1/admin/users/{new['user_id']}", json={"active": False})
    assert c.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    assert c.post("/v1/auth/login", json={"username": f"new{sfx}", "password": PASSWORD}).status_code == 401
    me = admin.call("GET", "/v1/auth/me")
    admin.call("PATCH", f"/v1/admin/users/{me['user_id']}", json={"active": False}, status=409)
    admin.call("PATCH", f"/v1/admin/users/{uuid.uuid4()}", json={"display_name": "ghost"}, status=404)
    svc = next(u for u in admin.call("GET", "/v1/admin/users")["users"] if u["username"] == f"svc{sfx}")
    api_token = admin.call("POST", f"/v1/admin/users/{svc['user_id']}/tokens", json={"ttl_days": 5})["token"]
    profile = Api(c, api_token).call("GET", "/v1/auth/me")
    assert profile["human"] is False
    admin.call("PATCH", f"/v1/admin/users/{svc['user_id']}", json={"revoke_tokens": True})
    assert c.get("/v1/auth/me", headers={"Authorization": f"Bearer {api_token}"}).status_code == 401


def test_bootstrap_admin_only_when_no_accounts(app_engine: Engine) -> None:
    with app_engine.begin() as conn:
        assert bootstrap_admin(conn, "late-admin", "a-long-password") is False  # accounts exist already


# ---------------------------------------------------------------------------------------------- capture
def test_widget_capture_review_and_update(env: dict[str, Any]) -> None:
    o = setup_org(env)
    author, rev, sen, admin = o["auth"], o["rev"], o["sen"], o["admin"]
    catalog = author.call("GET", "/v1/catalog")
    assert any(k["kind"] == "calculation" and k["attr_schema"]["fields"] for k in catalog["kinds"])
    topo = author.call("GET", "/v1/topology")["tenants"]
    assert [t["code"] for t in topo] == [o["code"]]

    r = author.call(
        "POST", "/v1/drafts",
        json={"source": "FORM", "send": True, "drafts": [item(
            "calculation", "Accrual", o["env"], attributes={"formula": "p*r/360"}, domain_codes=["lending"],
            financial_significance="HIGH",
        )]},
    )  # fmt: skip
    cs = r["sent"]["change_sets"][0]
    assert cs["status"] == "IN_REVIEW"
    detail = rev.call("GET", f"/v1/change-sets/{cs['change_set_id']}")
    it = detail["items"][0]
    assert it["attributes"] == {"formula": "p*r/360"}
    body = {"decisions": [{"change_item_id": it["change_item_id"], "decision": "APPROVE", "rationale": "ok"}]}
    author.call(
        "POST",
        f"/v1/change-sets/{cs['change_set_id']}/decisions",
        json=body,
        role="knowledge_reviewer",
        status=403,
    )
    rev.call(
        "POST",
        f"/v1/change-sets/{cs['change_set_id']}/decisions",
        json=body,
        role="knowledge_reviewer",
        status=403,
    )
    first = sen.call(
        "POST",
        f"/v1/change-sets/{cs['change_set_id']}/decisions",
        json=body,
        role="senior_knowledge_reviewer",
    )
    assert first["results"][0]["approvals_present"] == 1
    second = admin.call(
        "POST",
        f"/v1/change-sets/{cs['change_set_id']}/decisions",
        json=body,
        role="senior_knowledge_reviewer",
    )
    assert second["results"][0]["status"] == "VERIFIED"

    # identical content: skipped as unchanged; changed content: UPDATE against the verified version
    same = author.call("POST", "/v1/drafts", json={"source": "API", "send": True, "drafts": [item(
        "calculation", "Accrual", o["env"], attributes={"formula": "p*r/360"}, domain_codes=["LENDING"],
        financial_significance="HIGH")]})  # fmt: skip
    assert same["sent"]["unchanged"] and not same["sent"]["change_sets"]
    changed = author.call("POST", "/v1/drafts", json={"source": "API", "send": True, "drafts": [item(
        "calculation", "Accrual", o["env"], attributes={"formula": "p*r/365"}, domain_codes=["LENDING"],
        financial_significance="HIGH")]})  # fmt: skip
    cs2 = author.call("GET", f"/v1/change-sets/{changed['sent']['change_sets'][0]['change_set_id']}")
    assert cs2["items"][0]["op"] == "UPDATE"
    stats = author.call("GET", "/v1/stats")
    assert stats["verified"] >= 1 and stats["change_sets_in_review"] >= 1


def test_draft_validation_edit_discard(env: dict[str, Any]) -> None:
    o = setup_org(env)
    author = o["auth"]
    bad = [
        ({"kind": "nope", "scope": "SITE", "environment_id": o["env"], "name": "x"}, "UNKNOWN_ENTITY_KIND"),
        ({"kind": "site_rule", "scope": "PRODUCT", "name": "x"}, "SCOPE_NOT_ALLOWED"),
        ({"kind": "glossary_term", "scope": "SITE", "name": "x"}, "ENVIRONMENT_REQUIRED"),
        ({"kind": "glossary_term", "scope": "SITE", "environment_id": str(uuid.uuid4()), "name": "x"}, "NOT_FOUND"),
        ({"kind": "glossary_term", "scope": "PRODUCT", "environment_id": o["env"], "name": "x"}, "SCOPE_TARGET_MISMATCH"),
        ({"kind": "glossary_term", "scope": "SITE", "environment_id": o["env"], "name": "x", "domain_codes": ["ZZZ"]},
         "UNKNOWN_DOMAIN"),
        ({"kind": "glossary_term", "scope": "GENERIC", "name": "x"}, "SHARED_WRITE_FORBIDDEN"),
    ]  # fmt: skip
    for content, code in bad:
        r = author.call("POST", "/v1/drafts", json={"drafts": [{"content": content}]}, status=(403, 404, 422))
        assert r["gnosis_code"] == code, content
    observed = {
        "kind": "glossary_term",
        "scope": "SITE",
        "environment_id": o["env"],
        "name": "x",
        "status": "OBSERVED",
    }
    assert (
        author.call("POST", "/v1/drafts", json={"drafts": [{"content": observed}]}, status=422)["gnosis_code"]
        == "VALIDATION_ERROR"
    )
    ids = author.call("POST", "/v1/drafts", json={"drafts": [item("glossary_term", "Alpha", o["env"]),
                                                              item("glossary_term", "alpha", o["env"])]})["draft_ids"]  # fmt: skip
    author.call("POST", "/v1/drafts:send", json={"draft_ids": ids}, status=409)  # same key twice
    edited = author.call(
        "PUT",
        f"/v1/drafts/{ids[1]}",
        json={"content": item("faq", "Beta?", o["env"])["content"], "note": "n"},
    )
    assert edited["proposal"]["kind"] == "faq" and edited["note"] == "n"
    assert (
        author.call("POST", "/v1/drafts:discard", json={"draft_ids": [ids[0]], "reason": "dup"})["discarded"]
        == 1
    )
    author.call("POST", "/v1/drafts:discard", json={"draft_ids": [ids[0]]}, status=409)
    author.call(
        "PUT", f"/v1/drafts/{ids[0]}", json={"content": item("faq", "x", o["env"])["content"]}, status=409
    )
    author.call("GET", f"/v1/drafts/{uuid.uuid4()}", status=404)
    assert author.call("GET", f"/v1/drafts/{ids[1]}")["status"] == "PENDING"
    assert len(author.call("GET", "/v1/drafts?status=ALL&source=API")["drafts"]) == 2
    sent = author.call("POST", "/v1/drafts:send", json={"draft_ids": [ids[1]], "submit": False, "title": "t"})
    assert sent["change_sets"][0]["status"] == "OPEN"
    author.call("POST", "/v1/drafts:send", json={"draft_ids": [ids[1], ids[1]]}, status=422)


def test_chat_rule_based_and_ai(env: dict[str, Any]) -> None:
    o = setup_org(env)
    author = o["auth"]
    base = {"scope": "SITE", "environment_id": o["env"], "session_ref": "s1"}

    def say(text_: str, api: Api = author) -> dict[str, Any]:
        result: dict[str, Any] = api.call(
            "POST", "/v1/chat", json={**base, "messages": [{"role": "user", "content": text_}]}
        )
        return result

    assert "Tell me knowledge" in say("help")["reply"]
    r = say("Arrears means instalments past their due date. Loans above 1m must be approved by committee.")
    assert [d["kind"] for d in r["drafts"]] == ["glossary_term", "business_rule"]
    assert say("define DPD as days past due on the oldest instalment")["drafts"][0]["name"] == "DPD"
    assert say("Process: freeze postings; run accruals; reconcile")["drafts"][0]["kind"] == "process"
    assert say("Q: who approves write-offs? The credit committee")["drafts"][0]["kind"] == "faq"
    assert say("Calculation: penalty = overdue * rate")["drafts"][0]["kind"] == "calculation"
    assert "could not find" in say("What is a zorblax?")["reply"]
    assert "not sure" in say("Some free text without structure here")["reply"]
    # make something verified and ask about it
    ids = author.call(
        "POST",
        "/v1/drafts",
        json={
            "drafts": [item("glossary_term", "Nostro", o["env"], definition="Our account at another bank")]
        },
    )["draft_ids"]
    cs = author.call("POST", "/v1/drafts:send", json={"draft_ids": ids})["change_sets"][0]
    ci = o["rev"].call("GET", f"/v1/change-sets/{cs['change_set_id']}")["items"][0]["change_item_id"]
    o["rev"].call("POST", f"/v1/change-sets/{cs['change_set_id']}/decisions", role="knowledge_reviewer",
                  json={"decisions": [{"change_item_id": ci, "decision": "APPROVE", "rationale": "ok"}]})  # fmt: skip
    assert "Nostro" in say("What is a nostro?")["reply"]
    ai = Api(env["ai"], author.token, author.tenant)
    r = say("anything", ai)
    assert r["mode"] == "ai" and r["drafts"][0]["name"] == "AI rule"
    assert author.call("GET", "/v1/drafts?source=CHAT&batch_ref=chat:s1")["drafts"]


def test_document_upload_rules_ai_and_licence(env: dict[str, Any]) -> None:
    o = setup_org(env)
    author = o["auth"]
    licences = {lic["name"]: lic["licence_id"] for lic in author.call("GET", "/v1/catalog")["licences"]}
    internal, ai_ok = (
        licences["Bank internal document"],
        licences["Bank internal document (AI processing allowed)"],
    )
    doc = b"# Glossary\n\nDPD: Days past due on the oldest unpaid instalment.\n\nFees must be charged monthly.\n"

    def upload(data: bytes, name: str, lic: str, api: Api = author, status: int = 201, **form: str) -> Any:
        fields = {"licence_id": lic, "scope": "SITE", "environment_id": o["env"], **form}
        return api.call(
            "POST", "/v1/documents", files={"file": (name, io.BytesIO(data))}, data=fields, status=status
        )

    r = upload(doc, "g.md", internal)
    assert r["drafts"] == 2 and r["method"] == "RULES"
    assert upload(doc, "g.md", internal, status=409)["gnosis_code"] == "DOCUMENT_EXISTS"
    assert upload(b"x", "g.exe", internal, status=422)["gnosis_code"] == "UNSUPPORTED_DOCUMENT"
    assert upload(b"   ", "e.txt", internal, status=422)["gnosis_code"] == "EMPTY_DOCUMENT"
    upload(b"", "e.txt", internal, status=422)
    assert upload(b"abc defgh", "n.txt", str(uuid.uuid4()), status=404)["gnosis_code"] == "NOT_FOUND"
    drafts = author.call("GET", f"/v1/drafts?batch_ref=document:{r['artifact_id']}")["drafts"]
    assert {d["proposal"]["verification_basis"] for d in drafts} == {"DOCUMENTATION"}
    assert all(d["excerpt"] and d["evidence_id"] for d in drafts)
    sent = author.call("POST", "/v1/drafts:send", json={"draft_ids": [d["draft_id"] for d in drafts]})
    cs = author.call("GET", f"/v1/change-sets/{sent['change_sets'][0]['change_set_id']}")
    assert all(i["evidence"] and i["evidence"][0]["document"] == "g.md" for i in cs["items"])

    ai = Api(env["ai"], author.token, author.tenant)
    blocked = upload(b"Term: a definition here", "a.txt", internal, api=ai)
    assert blocked["method"] == "RULES" and blocked["notes"]
    allowed = upload(b"Another: a second definition", "b.txt", ai_ok, api=ai)
    assert allowed["method"] == "AI" and allowed["drafts"] == 1

    docs = author.call("GET", "/v1/documents")["documents"]
    assert {d["title"] for d in docs} >= {"g.md", "a.txt", "b.txt"}
    detail = author.call("GET", f"/v1/documents/{r['artifact_id']}")
    assert "DPD" in detail["text"]
    raw = author.client.get(
        f"/v1/documents/{r['artifact_id']}/file",
        headers={"Authorization": f"Bearer {author.token}", "X-Gnosis-Purpose": "REPORTING", "X-Gnosis-Tenant": author.tenant},
    )  # fmt: skip
    assert raw.content == doc
    author.call("GET", f"/v1/documents/{uuid.uuid4()}", status=404)
    author.call("GET", f"/v1/documents/{uuid.uuid4()}/file", status=404)


# ---------------------------------------------------------------------------------------------- discovery
def test_database_discovery(env: dict[str, Any], owner_url: str, owner_engine: Engine) -> None:
    o = setup_org(env)
    admin, author = o["admin"], o["auth"]
    schema = f"disc_{env['sfx']}"
    with owner_engine.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
        c.execute(text(f"CREATE TABLE {schema}.customer (id int PRIMARY KEY, name text NOT NULL)"))
        c.execute(
            text(
                f"CREATE TABLE {schema}.account (no text PRIMARY KEY, customer_id int REFERENCES {schema}.customer)"
            )
        )
        c.execute(text(f"COMMENT ON COLUMN {schema}.account.customer_id IS 'Owner of the account'"))
        c.execute(text(f"CREATE VIEW {schema}.v_accounts AS SELECT no FROM {schema}.account"))
    url = owner_url.replace("postgresql+psycopg://", "postgresql://")
    author.call(
        "POST",
        "/v1/sources",
        json={"environment_id": o["env"], "name": "db", "connection_url": url},
        status=403,
    )
    bad = admin.call(
        "POST",
        "/v1/sources",
        json={"environment_id": o["env"], "name": "x", "connection_url": "mysql://a@b/c"},
        status=422,
    )
    assert "PostgreSQL" in bad["detail"]
    admin.call(
        "POST",
        "/v1/sources",
        json={"environment_id": str(uuid.uuid4()), "name": "x", "connection_url": url},
        status=404,
    )
    src = admin.call(
        "POST",
        "/v1/sources",
        json={"environment_id": o["env"], "name": "Core DB", "connection_url": url, "schemas": [schema]},
    )["source_id"]
    listed = author.call("GET", "/v1/sources")["sources"]
    assert listed[0]["display_url"] and "***" in listed[0]["display_url"]

    run = admin.call("POST", f"/v1/sources/{src}:run")
    assert (
        run["status"] == "SUCCEEDED" and run["tables"] == 3 and run["columns"] == 5 and run["proposed"] == 8
    )
    drafts = admin.call("GET", f"/v1/drafts?batch_ref={run['batch_ref']}")["drafts"]
    fk = next(d for d in drafts if d["proposal"]["name"] == "account.customer_id")
    assert fk["proposal"]["definition"] == "Owner of the account"
    assert fk["proposal"]["attributes"]["references"] == f"{schema}.customer.id"
    sent = admin.call("POST", "/v1/drafts:send", json={"draft_ids": [d["draft_id"] for d in drafts]})
    assert sent["change_sets"][0]["status"] == "APPROVED"  # deterministic metadata facts auto-verify
    again = admin.call("POST", f"/v1/sources/{src}:run")
    assert again["proposed"] == 0 and again["unchanged"] == 8
    assert len(author.call("GET", f"/v1/sources/{src}/runs")["runs"]) == 2

    admin.call("POST", f"/v1/sources/{src}:suspend")
    assert admin.call("POST", f"/v1/sources/{src}:run", status=409)["gnosis_code"] == "SOURCE_NOT_APPROVED"
    admin.call("POST", f"/v1/sources/{src}:resume")
    admin.call("POST", f"/v1/sources/{uuid.uuid4()}:run", status=404)
    admin.call("POST", f"/v1/sources/{uuid.uuid4()}:suspend", status=404)

    broken = admin.call(
        "POST",
        "/v1/sources",
        json={
            "environment_id": o["env"],
            "name": "Broken",
            "connection_url": "postgresql://nobody:x@127.0.0.1:1/none",
        },
    )["source_id"]
    failed = admin.call("POST", f"/v1/sources/{broken}:run")
    assert failed["status"] == "FAILED" and failed["error"]
    eng = create_engine(owner_url)
    with eng.begin() as c:
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    eng.dispose()


def test_tenant_isolation_of_drafts_and_admin_only_topology(env: dict[str, Any]) -> None:
    o = setup_org(env)
    o["auth"].call("POST", "/v1/drafts", json={"drafts": [item("glossary_term", "Secret term", o["env"])]})
    o["auth"].call("POST", "/v1/sites", json={"code": "X", "name": "x"}, status=403)
    o["auth"].call("POST", "/v1/tenants", json={"code": "ZZ", "name": "x"}, status=403)
    assert any(d["proposal"]["name"] == "Secret term" for d in o["auth"].call("GET", "/v1/drafts")["drafts"])
    # a user of another organisation sees neither the draft nor the organisation
    c, sfx = env["client"], env["sfx"]
    with_other = o["admin"]
    other_code = f"OTHER{sfx}".upper()
    with_other.tenant = None
    with_other.call("POST", "/v1/tenants", json={"code": other_code, "name": "Other bank"})
    outsider_id = o["users"][f"sen{sfx}"]["user_id"]
    tenants = {
        t["code"]: t["tenant_id"]
        for t in Api(c, login(c, f"adm{sfx}")).call("GET", "/v1/topology")["tenants"]
    }
    with_other.token = login(c, f"adm{sfx}")
    with_other.call("PATCH", f"/v1/admin/users/{outsider_id}", json={"tenant_ids": [tenants[other_code]]})
    outsider = Api(c, login(c, f"sen{sfx}"), other_code)
    assert not any(
        d["proposal"]["name"] == "Secret term" for d in outsider.call("GET", "/v1/drafts")["drafts"]
    )
    assert [t["code"] for t in outsider.call("GET", "/v1/topology")["tenants"]] == [other_code]
    Api(c, outsider.token, o["code"]).call("GET", "/v1/drafts", status=403)


def test_guides_and_static_app(env: dict[str, Any]) -> None:
    c = env["client"]
    guides = c.get("/v1/guides").json()["guides"]
    assert guides and guides[0]["slug"].startswith("01")
    assert "# " in c.get(f"/v1/guides/{guides[0]['slug']}").json()["markdown"]
    assert c.get("/v1/guides/../../etc").status_code == 404
    assert c.get("/v1/guides/does-not-exist").status_code == 404
    page = c.get("/app/")
    assert page.status_code == 200 and "Content-Security-Policy" in page.headers
    assert c.get("/app/static/js/main.js").status_code == 200
    assert c.get("/", follow_redirects=False).status_code == 307
