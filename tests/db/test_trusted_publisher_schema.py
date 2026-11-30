"""Migrations 0005/0006: trusted_publisher (platform-wide RLS, revoke-only, CHECKs), gnosis_merged_into; upgrade."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from gnosis.context.db import tenant_transaction
from tests.db.conftest import World, create_database, ctx_for, head_revision, upgrade

pytestmark = [pytest.mark.db, pytest.mark.security]

INSERT = text(
    "INSERT INTO trusted_publisher (publisher, key_id, public_key, note, added_by) "
    "VALUES (:p, :k, :raw, :n, gen_random_uuid()) RETURNING publisher_id"
)


def key() -> tuple[bytes, str]:
    raw = secrets.token_bytes(32)  # the schema checks length and key id only (the service checks the curve)
    return raw, hashlib.sha256(raw).hexdigest()[:16]


def sqlstate(exc: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    state: str | None = getattr(exc.value.orig, "sqlstate", None)
    return state


def refused(conn: Connection, sql: str, params: dict[str, Any] | None = None) -> str | None:
    with pytest.raises(DBAPIError) as exc, conn.begin_nested():
        conn.execute(text(sql), params or {})
    return sqlstate(exc)


def test_only_shared_writers_read_and_write(app_engine: Engine, world: World) -> None:
    raw, kid = key()
    with tenant_transaction(app_engine, ctx_for(shared_write=True)) as c:
        pid = c.execute(INSERT, {"p": "svarm-schema", "k": kid, "raw": raw, "n": None}).scalar_one()
    with tenant_transaction(app_engine, ctx_for(world.tenant_a)) as c:
        assert c.execute(text("SELECT count(*) FROM trusted_publisher")).scalar() == 0
        other_raw, other_kid = key()
        with pytest.raises(DBAPIError) as exc, c.begin_nested():
            c.execute(INSERT, {"p": "client", "k": other_kid, "raw": other_raw, "n": None})
        assert sqlstate(exc) == "42501"
        updated = c.execute(
            text("UPDATE trusted_publisher SET revoked_at = now(), revoked_by = gen_random_uuid()")
        )
        assert updated.rowcount == 0
    with app_engine.connect() as c:  # no request context: nothing
        assert c.execute(text("SELECT count(*) FROM trusted_publisher")).scalar() == 0
    with tenant_transaction(app_engine, ctx_for(shared_write=True)) as c:
        assert c.execute(
            text("SELECT key_id FROM trusted_publisher WHERE publisher_id = :i"), {"i": pid}
        ).scalar() == kid  # fmt: skip
        # rows are never deleted
        assert refused(c, "DELETE FROM trusted_publisher WHERE publisher_id = :i", {"i": pid}) == "42501"


def test_revoke_only_and_checks(app_engine: Engine) -> None:
    raw, kid = key()
    with tenant_transaction(app_engine, ctx_for(shared_write=True)) as c:
        pid = c.execute(INSERT, {"p": "svarm-checks", "k": kid, "raw": raw, "n": "first"}).scalar_one()
        row = {"i": pid}
        # nothing but a revocation may change
        assert refused(c, "UPDATE trusted_publisher SET note = 'x' WHERE publisher_id = :i", row) == "42501"
        assert (
            refused(c, "UPDATE trusted_publisher SET publisher = 'other' WHERE publisher_id = :i", row)
            == "42501"
        )
        # revoked_at and revoked_by are set together
        assert (
            refused(c, "UPDATE trusted_publisher SET revoked_at = now() WHERE publisher_id = :i", row)
            == "23514"
        )
        c.execute(
            text(
                "UPDATE trusted_publisher SET revoked_at = now(), revoked_by = gen_random_uuid() "
                "WHERE publisher_id = :i"
            ),
            row,
        )
        # a revocation is permanent
        assert (
            refused(
                c,
                "UPDATE trusted_publisher SET revoked_at = NULL, revoked_by = NULL WHERE publisher_id = :i",
                row,
            )
            == "42501"
        )
        assert (
            refused(c, "UPDATE trusted_publisher SET revoked_at = now() WHERE publisher_id = :i", row)
            == "42501"
        )
        # the same key of the same publisher only once
        dup = {"p": "svarm-checks", "k": kid, "raw": raw, "n": None}
        with pytest.raises(DBAPIError) as exc, c.begin_nested():
            c.execute(INSERT, dup)
        assert sqlstate(exc) == "23505"
        other_raw, other_kid = key()
        bad: list[dict[str, Any]] = [
            {"p": "svarm-checks", "k": "0" * 16, "raw": other_raw, "n": None},  # key id mismatch
            {
                "p": "svarm-checks",
                "k": hashlib.sha256(b"x" * 31).hexdigest()[:16],
                "raw": b"x" * 31,
                "n": None,
            },
            {"p": "", "k": other_kid, "raw": other_raw, "n": None},
            {"p": "p" * 101, "k": other_kid, "raw": other_raw, "n": None},
            {"p": "svarm-checks", "k": other_kid, "raw": other_raw, "n": "n" * 501},
        ]
        for params in bad:
            with pytest.raises(DBAPIError) as exc, c.begin_nested():
                c.execute(INSERT, params)
            assert sqlstate(exc) == "23514", params["p"][:10]


def test_merged_into_walks_chains_and_needs_a_context(
    app_engine: Engine, owner_engine: Engine, world: World
) -> None:
    sfx = uuid.uuid4().hex[:8]
    with owner_engine.begin() as c:

        def entity(tenant: Any, env: Any, scope: str, kind: str, into: Any) -> Any:
            return c.execute(
                text(
                    "INSERT INTO knowledge_entity (tenant_id, scope, kind, canonical_key, environment_id, "
                    "merged_into) VALUES (:t, :s, :k, :key, :e, :m) RETURNING entity_id"
                ),
                {"t": tenant, "s": scope, "k": kind, "key": f"merged:{uuid.uuid4().hex}:{sfx}", "e": env,
                 "m": into},
            ).scalar_one()  # fmt: skip

        one = entity(None, None, "GENERIC", "banking_concept", world.entity_generic)
        two = entity(None, None, "GENERIC", "banking_concept", one)
        tenant_owned = entity(world.tenant_a, world.env_a, "SITE", "site_field", world.entity_generic)
    sql = text("SELECT entity_id, member_id FROM gnosis_merged_into(CAST(:ids AS uuid[]))")
    args = {"ids": [world.entity_generic]}
    with app_engine.connect() as c:
        assert c.execute(sql, args).all() == []
    with tenant_transaction(app_engine, ctx_for()) as c:  # sees merges beyond its row-level security
        found = {r.entity_id: r.member_id for r in c.execute(sql, args)}
    assert found == {
        one: world.entity_generic,
        two: world.entity_generic,
        tenant_owned: world.entity_generic,
    }


def test_upgrade_from_0004_keeps_existing_data(migrated: str) -> None:
    url = create_database(migrated, f"gnosis_upgrade_{uuid.uuid4().hex[:8]}")
    upgrade(url, "0004_transact")
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(
            text(
                "INSERT INTO package_import (tenant_id, publisher, key_id, package_code, semver, scope, "
                "bundle_sha256, batch_ref, imported_by) VALUES (NULL, 'svarm', 'k', 'p', '1.0.0', 'PRODUCT', "
                "sha256('x'::bytea), 'b', gen_random_uuid())"
            )
        )
    upgrade(url)
    raw, kid = key()
    with eng.begin() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == head_revision()
        assert c.execute(text("SELECT count(*) FROM package_import")).scalar() == 1
        c.execute(INSERT, {"p": "svarm", "k": kid, "raw": raw, "n": "upgraded"})
        assert c.execute(text("SELECT count(*) FROM trusted_publisher")).scalar() == 1
    eng.dispose()


# ------------------------------------------------------- migration 0006: merge-lineage depth (CR m2, AC2/AC4)
MERGED_INTO = text("SELECT entity_id, member_id, truncated FROM gnosis_merged_into(CAST(:ids AS uuid[]))")


def generic_entity(c: Connection, into: Any = None) -> Any:
    return c.execute(
        text(
            "INSERT INTO knowledge_entity (tenant_id, scope, kind, canonical_key, merged_into) "
            "VALUES (NULL, 'GENERIC', 'banking_concept', :key, :m) RETURNING entity_id"
        ),
        {"key": f"chain:{uuid.uuid4().hex}", "m": into},
    ).scalar_one()


def chain(owner: Engine, hops: int) -> tuple[Any, list[Any]]:
    """A member and ``hops`` entities merged into it one after the other (each into the previous one)."""
    with owner.begin() as c:
        member = previous = generic_entity(c)
        merged = []
        for _ in range(hops):
            previous = generic_entity(c, previous)
            merged.append(previous)
    return member, merged


@pytest.mark.parametrize(("hops", "truncated"), [(2, 0), (32, 0), (33, 1), (35, 3)])
def test_merged_into_reports_chains_deeper_than_the_limit(
    app_engine: Engine, owner_engine: Engine, hops: int, truncated: int
) -> None:
    member, merged = chain(owner_engine, hops)
    with tenant_transaction(app_engine, ctx_for()) as c:
        rows = c.execute(MERGED_INTO, {"ids": [member]}).all()
    found = {r.entity_id: r.truncated for r in rows}
    assert {r.member_id for r in rows} == {member}
    # the walk reaches at most one entity past the limit; that one is flagged, the ones within are not
    assert set(found) == set(merged[:33])
    assert [found[e] for e in merged[:33]] == [False] * min(hops, 32) + [True] * min(truncated, 1)


def function_security(c: Connection) -> tuple[Any, ...]:
    return tuple(
        c.execute(
            text(
                "SELECT pg_get_function_result(p.oid), p.prosecdef, p.proconfig, "
                "       has_function_privilege('gnosis_app', p.oid, 'EXECUTE'), "
                "       EXISTS (SELECT FROM aclexplode(p.proacl) a WHERE a.grantee = 0) "
                "FROM pg_proc p WHERE p.oid = 'gnosis_merged_into(uuid[])'::regprocedure"
            )
        ).one()
    )


EXPECTED_SECURITY = (
    "TABLE(entity_id uuid, member_id uuid, truncated boolean)",
    True,
    ["search_path=public, pg_temp"],
    True,
    False,  # PUBLIC has no EXECUTE
)


def test_merged_into_keeps_definer_search_path_and_grants(owner_engine: Engine) -> None:
    with owner_engine.connect() as c:
        assert function_security(c) == EXPECTED_SECURITY


def test_upgrade_from_0005_replaces_merged_into(migrated: str) -> None:
    url = create_database(migrated, f"gnosis_upgrade_{uuid.uuid4().hex[:8]}")
    upgrade(url, "0005_trusted_publishers")
    eng = create_engine(url)
    with eng.begin() as c:
        member = generic_entity(c)
        merged = generic_entity(c, member)
    upgrade(url)
    with eng.begin() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == head_revision()
        assert function_security(c) == EXPECTED_SECURITY
        c.execute(text("SELECT set_config('gnosis.principal', 'user:upgrade', true)"))
        assert [tuple(r) for r in c.execute(MERGED_INTO, {"ids": [member]})] == [(merged, member, False)]
    eng.dispose()
