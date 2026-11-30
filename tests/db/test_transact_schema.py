"""Migration 0004: Transact kinds, licence and overrides, PACKAGE drafts, package_import; upgrade with data."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from gnosis.context.db import tenant_transaction
from tests.db.conftest import World, create_database, ctx_for, upgrade

pytestmark = [pytest.mark.db]

TEMENOS = "0c6b1a3e-1d2f-4c5b-9a8e-000000000005"


def test_catalogue_licence_and_release_seeded(owner_engine: Engine) -> None:
    with owner_engine.connect() as c:
        kinds = {
            r.kind: (sorted(r.allowed_scopes), [f["key"] for f in r.attr_schema["fields"]])
            for r in c.execute(
                text("SELECT kind, allowed_scopes, attr_schema FROM entity_kind WHERE kind LIKE 't24_%'")
            )
        }
        lic = (
            c.execute(text("SELECT * FROM licence_policy WHERE licence_id = :l"), {"l": TEMENOS})
            .mappings()
            .one()
        )
        r26 = c.execute(
            text(
                "SELECT r.ordinal FROM product_release r JOIN product p ON p.product_id = r.product_id "
                "WHERE p.code = 'TEMENOS_TRANSACT' AND r.code = 'R26'"
            )
        ).scalar()
    assert kinds["t24_application"][0] == ["PRODUCT", "SITE"]
    assert kinds["t24_record_format"][0] == ["PRODUCT"]
    assert {"application", "field_no", "json_path", "xml_path", "view_column", "local_ref_position"} <= set(
        kinds["t24_field"][1]
    )
    assert lic["cross_client_reuse"] is False and lic["owner"] == "Temenos"
    assert lic["disclosure_policy"] == "SYNTHESIS_ONLY" and lic["external_llm_allowed"] is False
    assert r26 == 26


def test_package_drafts_imports_and_overrides_are_isolated(app_engine: Engine, world: World) -> None:
    with tenant_transaction(app_engine, ctx_for(world.tenant_a)) as c:
        c.execute(
            text(
                "INSERT INTO capture_draft (tenant_id, source, proposal, created_by, created_by_name) "
                "VALUES (:t, 'PACKAGE', '{}', gen_random_uuid(), 'x')"
            ),
            {"t": world.tenant_a},
        )
        c.execute(
            text(
                "INSERT INTO package_import (tenant_id, publisher, key_id, package_code, semver, scope, "
                "bundle_sha256, batch_ref, imported_by) VALUES (:t, 'svarm', 'k', 'p', '1.0.0', 'PRODUCT', "
                "sha256('x'::bytea), 'b', gen_random_uuid())"
            ),
            {"t": world.tenant_a},
        )
        # a client cannot set its own licence terms
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(
                text(
                    "INSERT INTO licence_override (licence_id, tenant_id, cross_client_reuse, updated_by) "
                    "VALUES (:l, :t, true, gen_random_uuid())"
                ),
                {"l": TEMENOS, "t": world.tenant_a},
            )
        # imports are immutable records
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(text("UPDATE package_import SET semver = '9.9.9'"))
    with tenant_transaction(app_engine, ctx_for(world.tenant_b)) as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM package_import WHERE tenant_id = :t"), {"t": world.tenant_a}
            ).scalar()
            == 0
        )
    with tenant_transaction(app_engine, ctx_for(shared_write=True)) as c:
        c.execute(
            text(
                "INSERT INTO licence_override (licence_id, tenant_id, cross_client_reuse, updated_by) "
                "VALUES (:l, :t, true, gen_random_uuid())"
            ),
            {"l": TEMENOS, "t": world.tenant_a},
        )
    with tenant_transaction(app_engine, ctx_for(world.tenant_b)) as c:
        assert c.execute(text("SELECT count(*) FROM licence_override")).scalar() == 0
    with tenant_transaction(app_engine, ctx_for(world.tenant_a)) as c:
        assert c.execute(text("SELECT count(*) FROM licence_override")).scalar() == 1
    with tenant_transaction(app_engine, ctx_for(shared_write=True)) as c:
        c.execute(text("DELETE FROM licence_override WHERE tenant_id = :t"), {"t": world.tenant_a})


def test_upgrade_from_0003_keeps_existing_data(migrated: str) -> None:
    url = create_database(migrated, f"gnosis_upgrade_{uuid.uuid4().hex[:8]}")
    upgrade(url, "0003_product")
    eng = create_engine(url)
    with eng.begin() as c:
        tenant = c.execute(
            text(
                "INSERT INTO tenant (code, name, deployment_mode, llm_policy_ref, data_region) "
                "VALUES ('OLD', 'Old bank', 'SHARED', 'default', 'EU') RETURNING tenant_id"
            )
        ).scalar_one()
        c.execute(
            text(
                "INSERT INTO capture_draft (tenant_id, source, proposal, created_by, created_by_name) "
                "VALUES (:t, 'DISCOVERY', '{\"name\": \"kept\"}', gen_random_uuid(), 'x')"
            ),
            {"t": tenant},
        )
    upgrade(url)
    with eng.begin() as c:
        assert (
            c.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005_trusted_publishers"
        )
        assert c.execute(text("SELECT proposal->>'name' FROM capture_draft")).scalar() == "kept"
        c.execute(
            text(
                "INSERT INTO capture_draft (tenant_id, source, proposal, created_by, created_by_name) "
                "VALUES (:t, 'PACKAGE', '{}', gen_random_uuid(), 'x')"
            ),
            {"t": tenant},
        )
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(
                text(
                    "INSERT INTO capture_draft (tenant_id, source, proposal, created_by, created_by_name) "
                    "VALUES (:t, 'NOPE', '{}', gen_random_uuid(), 'x')"
                ),
                {"t": tenant},
            )
    eng.dispose()


def test_effective_licence_needs_a_request_context(app_engine: Engine, world: World) -> None:
    sql = text("SELECT count(*) FROM gnosis_effective_licence(CAST(:l AS uuid), CAST(:t AS uuid))")
    args = {"l": TEMENOS, "t": world.tenant_a}
    with app_engine.connect() as c:
        assert c.execute(sql, args).scalar_one() == 0
    with tenant_transaction(app_engine, ctx_for(world.tenant_a)) as c:
        assert c.execute(sql, args).scalar_one() == 1
