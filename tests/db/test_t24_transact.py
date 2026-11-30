"""Transact (TAFJ) discovery and the Transact API against a synthetic TAFJ schema.

The schema copies the shapes of an R25 installation (F_STANDARD_SELECTION, F_PGM_FILE, FBNK_ACCOUNT with
V_FBNK_ACCOUNT); the source is registered with a login role that may read only the two dictionary tables,
so a successful run proves discovery never reads application data rows.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from tests.db import test_product_flow as flow
from tests.unit.test_t24_adapter import SS_ACCOUNT

pytestmark = [pytest.mark.db]

env = flow.env  # the API test environment (accounts, settings) of the product flow tests
TEMENOS = "0c6b1a3e-1d2f-4c5b-9a8e-000000000005"

SS_CUSTOMER = {
    "1": ["@ID", "MNEMONIC", "SECTOR"],
    "2": ["D", "D", "D"],
    "3": ["0", "1", "2"],
    "10": ["S", "S", "S"],
}
# PGM.FILE describes itself in SS; PRODUCT sits at field 7 here (the adapter must not assume a position).
SS_PGM_FILE = {
    "1": ["@ID", "TYPE", "SCREEN.TITLE", "PRODUCT"],
    "2": ["D", "D", "D", "D"],
    "3": ["0", "1", "2", "7"],
}


def _view(schema: str) -> str:
    return f"""CREATE VIEW {schema}."V_FBNK_ACCOUNT" AS SELECT a.recid AS "RECID",
        a.xmlrecord ->> '1' AS "CUSTOMER",
        a.xmlrecord ->> '2' AS "CATEGORY",
        (a.xmlrecord -> '3') ->> 0 AS "ACCOUNT_TITLE_1",
        a.xmlrecord -> '3' AS "ACCOUNT_TITLE_1_3",
        ((a.xmlrecord -> '20') -> 0) ->> 0 AS "LOCAL_REF_1",
        ((a.xmlrecord -> '20') -> 1) ->> 0 AS "LOCAL_REF_2",
        {schema}.tafjfn_account_balance(a.recid, a.xmlrecord, 'X,Y') AS "WORKING_BALANCE",
        {schema}.tafj_join(a.xmlrecord ->> '1', 'CUSTOMER', '2') AS "CUSTOMER_SECTOR",
        substring(a.recid, 9, 4) AS "ID_SUFFIX"
      FROM {schema}."FBNK_ACCOUNT" a"""


@pytest.fixture
def tafj(owner_engine: Engine, owner_url: str) -> Iterator[dict[str, Any]]:
    """A TAFJ-shaped schema and a read-only role that can read only its dictionary tables."""
    sfx = uuid.uuid4().hex[:8]
    schema, role = f"t24_{sfx}", f"t24ro_{sfx}"
    with owner_engine.begin() as c:
        c.execute(text(f"CREATE SCHEMA {schema}"))
        for table in ("F_STANDARD_SELECTION", "F_PGM_FILE", "FBNK_ACCOUNT"):
            c.execute(text(f'CREATE TABLE {schema}."{table}" (recid varchar PRIMARY KEY, xmlrecord jsonb)'))
        c.execute(text(f"CREATE TABLE {schema}.fbnk_customer (recid varchar PRIMARY KEY, xmlrecord jsonb)"))
        c.execute(
            text(
                f"CREATE FUNCTION {schema}.tafjfn_account_balance(r varchar, x jsonb, p text) RETURNS text "
                "LANGUAGE sql IMMUTABLE AS $$ SELECT x->>'1' $$"
            )
        )
        c.execute(
            text(
                f"CREATE FUNCTION {schema}.tafj_join(a text, b text, f text) RETURNS text "
                "LANGUAGE sql IMMUTABLE AS $$ SELECT a $$"
            )
        )
        c.execute(text(_view(schema)))
        c.execute(
            text(
                f"CREATE VIEW {schema}.v_fbnk_customer AS SELECT c.recid AS \"RECID\", c.xmlrecord ->> '1' AS "
                f'"MNEMONIC", c.xmlrecord ->> \'2\' AS "SECTOR" FROM {schema}.fbnk_customer c'
            )
        )
        ss = {"ACCOUNT": SS_ACCOUNT, "CUSTOMER": SS_CUSTOMER, "PGM.FILE": SS_PGM_FILE}
        for recid, rec in ss.items():
            c.execute(
                text(f'INSERT INTO {schema}."F_STANDARD_SELECTION" VALUES (:r, CAST(:x AS jsonb))'),
                {"r": recid, "x": json.dumps(rec)},
            )
        for recid, product in (("ACCOUNT", "EB"), ("CUSTOMER", "ST"), ("COMPANY", "EB")):
            c.execute(
                text(f'INSERT INTO {schema}."F_PGM_FILE" VALUES (:r, CAST(:x AS jsonb))'),
                {"r": recid, "x": json.dumps({"1": "H", "2": recid, "7": product})},
            )
        c.execute(
            text(f'INSERT INTO {schema}."FBNK_ACCOUNT" VALUES (\'12345\', \'{{"1": "SECRET-CLIENT-DATA"}}\')')
        )
        c.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'ro-test-password'"))
        c.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
        c.execute(text(f'GRANT SELECT ON {schema}."F_STANDARD_SELECTION", {schema}."F_PGM_FILE" TO {role}'))
    url = make_url(owner_url).set(drivername="postgresql", username=role, password="ro-test-password")
    yield {"schema": schema, "url": url.render_as_string(hide_password=False), "owner": owner_engine}
    with owner_engine.begin() as c:
        c.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        c.execute(text(f"DROP ROLE {role}"))


def register(admin: flow.Api, o: dict[str, Any], t: dict[str, Any], name: str, **extra: Any) -> str:
    body = {
        "environment_id": o["env"],
        "name": name,
        "connection_url": t["url"],
        "t24_schema": t["schema"],
        **extra,
    }
    source_id: str = admin.call("POST", "/v1/sources", json=body)["source_id"]
    return source_id


def pending(api: flow.Api, prefix: str) -> list[dict[str, Any]]:
    drafts: list[dict[str, Any]] = api.call("GET", "/v1/drafts?limit=1000")["drafts"]
    return [d for d in drafts if (d["batch_ref"] or "").startswith(prefix)]


def discover_and_verify(e: dict[str, Any], t: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Organisation with a Transact source whose ACCOUNT and CUSTOMER knowledge is verified."""
    o = flow.setup_org(e)
    admin = o["admin"]
    src = register(admin, o, t, "Transact")
    admin.call("POST", f"/v1/sources/{src}:run")
    admin.call("POST", f"/v1/transact/sources/{src}:capture", json={"applications": ["CUSTOMER"]})
    ids = [d["draft_id"] for d in pending(admin, f"discovery:{src}:t24:")]
    sent = admin.call("POST", "/v1/drafts:send", json={"draft_ids": ids})
    assert {cs["status"] for cs in sent["change_sets"]} == {"APPROVED"}
    return o, src


# ---------------------------------------------------------------------------------------------- discovery
def test_discovery_core_set_drafts_scopes_and_reruns(env: dict[str, Any], tafj: dict[str, Any]) -> None:  # noqa: PLR0915
    o = flow.setup_org(env)
    admin = o["admin"]
    src = register(admin, o, tafj, "Transact UAT")
    listed = {s["source_id"]: s for s in admin.call("GET", "/v1/sources")["sources"]}
    assert listed[src]["adapter"] == "t24_tafj"

    run = admin.call("POST", f"/v1/sources/{src}:run")
    assert run["status"] == "SUCCEEDED", run
    # core set = EB applications from PGM.FILE that have a dictionary record (COMPANY has none; CUSTOMER is ST)
    assert run["core_set"] is True and run["applications"] == 1 and run["not_found"] == []
    # environment runs R24: XML by default; the catalogue says jsonb, which is reported, not acted on
    assert run["record_format"] == "XML" and "JSON" in run["warnings"][0]
    assert run["mismatches"] == 0 and run["fields"] == 10 and run["proposed"] == 11

    drafts = {d["proposal"]["canonical_key"]: d for d in pending(admin, f"discovery:{src}:t24:ACCOUNT:")}
    assert len(drafts) == 11
    application = drafts["t24:ACCOUNT"]["proposal"]
    assert application["kind"] == "t24_application" and application["scope"] == "PRODUCT"
    assert (
        application["attributes"]["tables"] == ["FBNK_ACCOUNT"]
        and application["attributes"]["view"] == "V_FBNK_ACCOUNT"
    )
    customer = drafts["t24:ACCOUNT>CUSTOMER"]
    assert customer["tenant_id"] == o["tenant_id"] and customer["evidence_id"]
    c = customer["proposal"]
    assert (c["scope"], c["shared"], c["status"], c["verification_basis"]) == (
        "PRODUCT",
        False,
        "OBSERVED",
        "SOURCE_METADATA",
    )
    assert c["product_id"] and c["environment_id"] is None
    assert (c["attributes"]["json_path"], c["attributes"]["view_column"]) == ('$."1"', "CUSTOMER")
    title = drafts["t24:ACCOUNT>ACCOUNT.TITLE.1"]["proposal"]["attributes"]
    assert (title["json_path"], title["multiplicity"], title["view_column"]) == (
        '$."3"[*]',
        "MULTI",
        "ACCOUNT_TITLE_1",
    )
    seg = drafts["t24:ACCOUNT>SEGMENT.CODE"]["proposal"]
    assert (seg["scope"], seg["environment_id"]) == ("SITE", o["env"])
    assert (seg["attributes"]["json_path"], seg["attributes"]["view_column"]) == (
        '$."20"[0][*]',
        "LOCAL_REF_1",
    )
    assert seg["attributes"]["xml_path"] == '/row/c20[@s="1"]'
    assert drafts["t24:ACCOUNT>WORKING.BALANCE"]["proposal"]["attributes"]["view_column"] == "WORKING_BALANCE"

    # a targeted capture of CUSTOMER leaves the pending ACCOUNT drafts alone
    cust = admin.call("POST", f"/v1/transact/sources/{src}:capture", json={"applications": ["customer"]})
    assert cust["core_set"] is False and cust["applications"] == 1 and cust["proposed"] == 4
    assert len(pending(admin, f"discovery:{src}:t24:ACCOUNT:")) == 11
    missing = admin.call("POST", f"/v1/transact/sources/{src}:capture", json={"applications": ["NOPE"]})
    assert missing["not_found"] == ["NOPE"] and missing["proposed"] == 0

    ids = [d["draft_id"] for d in pending(admin, f"discovery:{src}:t24:")]
    sent = admin.call("POST", "/v1/drafts:send", json={"draft_ids": ids})
    assert {cs["status"] for cs in sent["change_sets"]} == {"APPROVED"}  # client metadata facts auto-verify
    again = admin.call("POST", f"/v1/sources/{src}:run")
    assert (again["proposed"], again["unchanged"]) == (0, 11)

    # a changed dictionary proposes only the change (an UPDATE)
    changed = {**SS_ACCOUNT, "5": ["", "", "", "", "", "MD3", ""]}
    with tafj["owner"].begin() as conn:
        conn.execute(
            text(
                f"UPDATE {tafj['schema']}.\"F_STANDARD_SELECTION\" SET xmlrecord = CAST(:x AS jsonb) WHERE recid = 'ACCOUNT'"
            ),
            {"x": json.dumps(changed)},
        )
    third = admin.call("POST", f"/v1/sources/{src}:run")
    assert third["proposed"] == 1
    upd = pending(admin, f"discovery:{src}:t24:ACCOUNT:")
    assert [d["proposal"]["attributes"]["conversion"] for d in upd] == ["MD3"]
    # an earlier pending run of the same application is superseded by the next one
    assert admin.call("POST", f"/v1/sources/{src}:run")["superseded_drafts"] == 1

    # errors: unknown/invalid application names, non-Transact sources
    bad = admin.call(
        "POST", f"/v1/transact/sources/{src}:capture", json={"applications": ["A;DROP"]}, status=422
    )
    assert bad["gnosis_code"] == "INVALID_APPLICATION"
    sql_src = register(admin, o, {**tafj, "schema": "public"}, "Not transact")
    assert (
        admin.call("GET", f"/v1/transact/sources/{sql_src}/applications", status=409)["gnosis_code"]
        == "NOT_T24_SOURCE"
    )
    admin.call("GET", f"/v1/transact/sources/{uuid.uuid4()}/applications", status=404)
    admin.call("POST", f"/v1/sources/{src}:suspend")
    assert (
        admin.call("GET", f"/v1/transact/sources/{src}/applications", status=409)["gnosis_code"]
        == "SOURCE_NOT_APPROVED"
    )


def test_record_format_config_and_live_browse(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    explicit = register(admin, o, tafj, "Explicit JSON", record_format="JSON")
    apps = admin.call("GET", f"/v1/transact/sources/{explicit}/applications?q=acc")
    assert apps["applications"] == ["ACCOUNT"]
    described = admin.call("GET", f"/v1/transact/sources/{explicit}/applications/ACCOUNT")
    assert (described["storage"], described["warnings"], described["view_columns"]) == ("JSON", [], 10)
    assert described["mismatches"] == []
    admin.call("GET", f"/v1/transact/sources/{explicit}/applications/NOPE", status=404)
    # an explicit XML setting wins over the release and is checked against the catalogue
    forced = register(admin, o, tafj, "Explicit XML", record_format="XML")
    xml = admin.call("GET", f"/v1/transact/sources/{forced}/applications/CUSTOMER")
    assert xml["storage"] == "XML" and xml["warnings"]
    # release R26 or later defaults to JSON
    inst = admin.call("GET", "/v1/topology")["tenants"][0]["sites"][0]["instances"][0]["instance_id"]
    r26 = admin.call(
        "POST", "/v1/environments",
        json={"instance_id": inst, "code": "NEXT", "env_class": "TEST", "release_code": "R26"},
    )["environment_id"]  # fmt: skip
    newer = register(admin, {**o, "env": r26}, tafj, "R26")
    assert admin.call("GET", f"/v1/transact/sources/{newer}/applications/ACCOUNT")["storage"] == "JSON"
    # the author (not an administrator) cannot browse a live source
    o["auth"].call("GET", f"/v1/transact/sources/{explicit}/applications", status=403)


def test_r25_defaults_to_json_and_explicit_xml_wins(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    inst = admin.call("GET", "/v1/topology")["tenants"][0]["sites"][0]["instances"][0]["instance_id"]
    r25 = admin.call(
        "POST", "/v1/environments",
        json={"instance_id": inst, "code": "MODELBANK", "env_class": "TEST", "release_code": "R25"},
    )["environment_id"]  # fmt: skip
    on_r25 = register(admin, {**o, "env": r25}, tafj, "R25 model bank")
    run = admin.call("POST", f"/v1/sources/{on_r25}:run")
    assert run["status"] == "SUCCEEDED" and run["record_format"] == "JSON"
    assert run["warnings"] == []  # the catalogue (jsonb) agrees with the default
    browsed = admin.call("GET", f"/v1/transact/sources/{on_r25}/applications/ACCOUNT")
    assert (browsed["storage"], browsed["warnings"]) == ("JSON", [])
    # an explicit XML setting on R25 still wins over the release default
    forced = register(admin, {**o, "env": r25}, tafj, "R25 forced XML", record_format="XML")
    assert admin.call("POST", f"/v1/sources/{forced}:run")["record_format"] == "XML"
    xml = admin.call("GET", f"/v1/transact/sources/{forced}/applications/ACCOUNT")
    assert xml["storage"] == "XML" and xml["warnings"]


def test_unreachable_source_is_reported(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    src = register(admin, o, tafj, "T24", adapter="t24_tafj")
    broken = register(
        admin, o, {**tafj, "url": "postgresql://nobody:x@127.0.0.1:1/none"}, "Down", adapter="t24_tafj"
    )
    assert (
        admin.call("GET", f"/v1/transact/sources/{broken}/applications", status=502)["gnosis_code"]
        == "SOURCE_UNAVAILABLE"
    )
    failed = admin.call("POST", f"/v1/sources/{broken}:run")
    assert failed["status"] == "FAILED"
    # a source explicitly marked t24_tafj without PGM.FILE access cannot resolve the core set
    with tafj["owner"].begin() as c:
        c.execute(text(f"DELETE FROM {tafj['schema']}.\"F_STANDARD_SELECTION\" WHERE recid = 'PGM.FILE'"))
    assert admin.call("POST", f"/v1/sources/{src}:run")["status"] == "FAILED"


def test_core_set_keeps_application_types_and_is_capped(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    with tafj["owner"].begin() as c:
        for recid, kind in (
            ("DATES", "H"),
            ("BATCH.JOB", "B"),
        ):  # an EB application and an EB non-application
            c.execute(
                text(f'INSERT INTO {tafj["schema"]}."F_STANDARD_SELECTION" VALUES (:r, CAST(:x AS jsonb))'),
                {"r": recid, "x": json.dumps(SS_CUSTOMER)},
            )
            c.execute(
                text(f'INSERT INTO {tafj["schema"]}."F_PGM_FILE" VALUES (:r, CAST(:x AS jsonb))'),
                {"r": recid, "x": json.dumps({"1": kind, "7": "EB"})},
            )
    full = admin.call("POST", f"/v1/sources/{register(admin, o, tafj, 'Full')}:run")
    assert (full["applications"], full["core_total"], full["core_truncated"]) == (2, 2, False)
    assert set(full["snapshot"]) == {"ACCOUNT", "DATES"}  # BATCH.JOB (type B) is not an application
    capped = admin.call("POST", f"/v1/sources/{register(admin, o, tafj, 'Capped', core_set_limit=1)}:run")
    assert (capped["applications"], capped["core_total"], capped["core_truncated"]) == (1, 2, True)
    assert any("core set cut to 1 of 2" in w for w in capped["warnings"])


def test_unexpected_adapter_errors_fail_the_run(
    env: dict[str, Any], tafj: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    src = register(admin, o, tafj, "Odd")

    def boom(*_: Any, **__: Any) -> Any:
        raise ValueError("invalid literal for int() with base 10: 'x'")

    monkeypatch.setattr("gnosis.adapters.t24_tafj.snapshot", boom)
    run = admin.call("POST", f"/v1/sources/{src}:run")
    assert run["status"] == "FAILED" and "invalid literal" in run["error"]


# ---------------------------------------------------------------------------------------------- transact API
def _count(owner: Engine) -> dict[str, int]:
    tables = (
        "capture_draft",
        "knowledge_entity",
        "entity_version",
        "snapshot",
        "discovery_run",
        "source_artifact",
        "audit_event",
    )
    with owner.connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


def test_record_decoder_persists_nothing(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    src = register(admin, o, tafj, "Decode")
    before = _count(tafj["owner"])
    record = {"1": "100001", "3": ["Main", "Second"], "20": [["A1"], ["LOW"]], "col_counter": 20}
    out = admin.call(
        "POST",
        "/v1/transact:decode",
        json={"record": json.dumps(record), "source_id": src, "application": "ACCOUNT"},
    )
    names = {f["name"]: f["value"] for f in out["fields"]}
    assert (
        names["CUSTOMER"] == "100001"
        and names["SEGMENT.CODE"] == ["A1"]
        and out["other_keys"] == ["col_counter"]
    )
    xml = admin.call(
        "POST", "/v1/transact:decode",
        json={"record": '<row id="1"><c1>9</c1><c3>T</c3></row>', "source_id": src, "application": "ACCOUNT"},
    )  # fmt: skip
    assert xml["format"] == "XML" and {f["name"] for f in xml["fields"]} == {"CUSTOMER", "ACCOUNT.TITLE.1"}
    text_record = json.dumps(record)
    plain = o["auth"].call("POST", "/v1/transact:decode", json={"record": text_record})
    assert plain["fields"][0] == {"field_no": 1, "name": None, "value": "100001"}
    assert _count(tafj["owner"]) == before
    o["auth"].call("POST", "/v1/transact:decode", json={"record": text_record, "source_id": src}, status=403)
    admin.call("POST", "/v1/transact:decode", json={"record": text_record, "source_id": src}, status=422)
    # a malformed application name is a validation error, not a server error
    for app_name in ("A B", "   ", ""):
        bad_app = {"record": text_record, "source_id": src, "application": app_name}
        assert (
            admin.call("POST", "/v1/transact:decode", json=bad_app, status=422)["gnosis_code"]
            == "VALIDATION_ERROR"
        )
    refused = admin.call("POST", "/v1/transact:decode", json={"record": "<!DOCTYPE x><row/>"}, status=422)
    assert refused["gnosis_code"] == "RECORD_REFUSED"
    # malformed input is a 4xx answer, never a server error
    for bad in ('<row><c1 m="x">1</c1></row>', '{"1": ' + "[" * 100_000 + "]" * 100_000 + "}"):
        assert (
            admin.call("POST", "/v1/transact:decode", json={"record": bad}, status=422)["gnosis_code"]
            == "RECORD_INVALID"
        )
    # only text is accepted (a JSON object would bypass the size limit), and text is size-limited
    assert (
        admin.call("POST", "/v1/transact:decode", json={"record": record}, status=422)["gnosis_code"]
        == "VALIDATION_ERROR"
    )
    huge = '{"1": "' + "x" * 1_000_001 + '"}'
    assert (
        admin.call("POST", "/v1/transact:decode", json={"record": huge}, status=422)["gnosis_code"]
        == "VALIDATION_ERROR"
    )
    assert _count(tafj["owner"]) == before


def test_share_honours_global_licence_and_client_overrides(env: dict[str, Any], tafj: dict[str, Any]) -> None:  # noqa: PLR0915
    o, _ = discover_and_verify(env, tafj)
    admin, c, sfx = o["admin"], env["client"], env["sfx"]
    key = "t24:ACCOUNT>CATEGORY"
    explained = admin.call("GET", f"/v1/transact/fields?key={key}")["items"]
    mine = next(i for i in explained if i["tenant_id"] == o["tenant_id"])
    assert (
        mine["kind"] == "t24_field" and mine["attributes"]["json_path"] == '$."2"' and mine["shared"] is False
    )

    refused = admin.call("POST", "/v1/transact:share", json={"entity_ids": [mine["entity_id"]]}, status=409)
    assert refused["gnosis_code"] == "IP_NOT_CLEARED"
    o["auth"].call("POST", "/v1/transact:share", json={"entity_ids": [mine["entity_id"]]}, status=403)

    # a second client with its own client-derived Transact field
    admin.tenant = None
    other = admin.call("POST", "/v1/tenants", json={"code": f"OTH{sfx}".upper(), "name": "Other"})[
        "tenant_id"
    ]
    with tafj["owner"].begin() as conn:
        ent = conn.execute(
            text(
                "INSERT INTO knowledge_entity (tenant_id, scope, kind, canonical_key, product_id) "
                "SELECT :t, 'PRODUCT', 't24_field', :k, product_id FROM product WHERE code = 'TEMENOS_TRANSACT' "
                "RETURNING entity_id"
            ),
            {"t": other, "k": key},
        ).scalar_one()
        ver = conn.execute(
            text(
                "INSERT INTO entity_version (entity_id, tenant_id, version_no, status, name, epistemic_class, "
                "verification_basis, produced_by, content_hash) VALUES (:e, :t, 1, 'OBSERVED', 'ACCOUNT>CATEGORY', "
                "'FACT', 'SOURCE_METADATA', 'test', sha256('x'::bytea)) RETURNING version_id"
            ),
            {"e": ent, "t": other},
        ).scalar_one()
        conn.execute(
            text("INSERT INTO entity_head (entity_id, tenant_id, working_version) VALUES (:e, :t, :v)"),
            {"e": ent, "t": other, "v": ver},
        )
    admin.token = flow.login(c, f"adm{sfx}")
    me = admin.call("GET", "/v1/auth/me")
    admin.call("PATCH", f"/v1/admin/users/{me['user_id']}", json={"tenant_ids": [o["tenant_id"], other]})
    admin.token = flow.login(c, f"adm{sfx}")

    # client A's own licence allows reuse: A may share, B is still refused
    o["auth"].call(
        "PUT",
        f"/v1/admin/licences/{TEMENOS}/tenants/{o['tenant_id']}",
        json={"cross_client_reuse": True},
        status=403,
    )
    eff = admin.call(
        "PUT", f"/v1/admin/licences/{TEMENOS}/tenants/{o['tenant_id']}", json={"cross_client_reuse": True}
    )
    assert eff["cross_client_reuse"] is True and eff["overridden"] is True
    overrides = admin.call("GET", f"/v1/admin/licences/{TEMENOS}/tenants")["overrides"]
    assert [x["tenant_id"] for x in overrides] == [o["tenant_id"]]
    admin.tenant = o["code"]
    shared = admin.call("POST", "/v1/transact:share", json={"entity_ids": [mine["entity_id"]]})
    assert len(shared["draft_ids"]) == 1
    draft = admin.call("GET", f"/v1/drafts/{shared['draft_ids'][0]}")
    assert (
        draft["tenant_id"] is None
        and draft["proposal"]["status"] == "CANDIDATE"
        and draft["proposal"]["shared"] is True
    )
    assert draft["evidence_id"]
    admin.tenant = f"OTH{sfx}".upper()
    assert (
        admin.call("POST", "/v1/transact:share", json={"entity_ids": [str(ent)]}, status=409)["gnosis_code"]
        == "IP_NOT_CLEARED"
    )

    # clearing the override reverts client A to the global licence
    admin.tenant = o["code"]
    admin.call("DELETE", f"/v1/admin/licences/{TEMENOS}/tenants/{o['tenant_id']}")
    admin.call("DELETE", f"/v1/admin/licences/{TEMENOS}/tenants/{o['tenant_id']}", status=404)
    admin.call("POST", "/v1/transact:share", json={"entity_ids": [mine["entity_id"]]}, status=409)

    # the global licence switch applies to every client without an override
    o["auth"].call("PATCH", f"/v1/admin/licences/{TEMENOS}", json={"cross_client_reuse": True}, status=403)
    admin.call("PATCH", f"/v1/admin/licences/{uuid.uuid4()}", json={"cross_client_reuse": True}, status=404)
    try:
        assert admin.call("PATCH", f"/v1/admin/licences/{TEMENOS}", json={"cross_client_reuse": True})[
            "cross_client_reuse"
        ]
        catalog = admin.call("GET", "/v1/catalog")["licences"]
        assert next(lic for lic in catalog if lic["licence_id"] == TEMENOS)["cross_client_reuse"] is True
        admin.tenant = f"OTH{sfx}".upper()
        assert (
            len(admin.call("POST", "/v1/transact:share", json={"entity_ids": [str(ent)]})["draft_ids"]) == 1
        )
        # a client override can also forbid what the global licence allows
        admin.call("PUT", f"/v1/admin/licences/{TEMENOS}/tenants/{other}", json={"cross_client_reuse": False})
        admin.call("POST", "/v1/transact:share", json={"entity_ids": [str(ent)]}, status=409)
    finally:
        admin.call("PATCH", f"/v1/admin/licences/{TEMENOS}", json={"cross_client_reuse": False})
    admin.call("POST", "/v1/transact:share", json={"entity_ids": [str(ent), str(ent)]}, status=422)
    admin.call("POST", "/v1/transact:share", json={"entity_ids": [str(uuid.uuid4())]}, status=404)

    with tafj["owner"].connect() as conn:
        actions = [
            (r.action, r.details)
            for r in conn.execute(
                text("SELECT action, details FROM audit_event WHERE object_ref = :o ORDER BY seq"),
                {"o": f"licence:{TEMENOS}"},
            )
        ]
    names = [a for a, _ in actions]
    assert {"licence.override_set", "licence.override_cleared", "licence.updated"} <= set(names)
    updated = [d for a, d in actions if a == "licence.updated"][-2:]
    assert (
        updated[0]["before"]["cross_client_reuse"] is False
        and updated[0]["after"]["cross_client_reuse"] is True
    )
    assert updated[1]["after"]["cross_client_reuse"] is False


def test_share_rejects_non_transact_items(env: dict[str, Any], tafj: dict[str, Any]) -> None:
    o, _ = discover_and_verify(env, tafj)
    admin = o["admin"]
    site = admin.call("GET", "/v1/transact/fields?key=t24:ACCOUNT>SEGMENT.CODE")["items"][0]
    assert site["scope"] == "SITE"
    assert (
        admin.call("POST", "/v1/transact:share", json={"entity_ids": [site["entity_id"]]}, status=409)[
            "gnosis_code"
        ]
        == "NOT_SHAREABLE"
    )


def test_starter_knowledge_goes_to_human_review(env: dict[str, Any]) -> None:
    o = flow.setup_org(env)
    admin = o["admin"]
    o["auth"].call("POST", "/v1/transact/starter-knowledge", status=403)
    first = admin.call("POST", "/v1/transact/starter-knowledge")
    if first["draft_ids"]:  # another test run in this database may have proposed them already
        cs = first["sent"]["change_sets"][0]
        assert cs["status"] == "IN_REVIEW" and cs["tenant_id"] is None
        detail = admin.call("GET", f"/v1/change-sets/{cs['change_set_id']}")
        assert {i["kind"] for i in detail["items"]} == {"t24_record_format"}
    assert admin.call("POST", "/v1/transact/starter-knowledge")["draft_ids"] == []


def test_transact_page_and_guides_are_served(env: dict[str, Any]) -> None:
    c = env["client"]
    slugs = [g["slug"] for g in c.get("/v1/guides").json()["guides"]]
    assert {"07-transact-knowledge", "08-distribution"} <= set(slugs)
    assert "# Temenos Transact knowledge" in c.get("/v1/guides/07-transact-knowledge").json()["markdown"]
    for path in ("/app/static/js/pages/transact.js", "/app/static/js/pages/packages.js"):
        assert c.get(path).status_code == 200
