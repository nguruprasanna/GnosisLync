"""Transact knowledge kinds, client-licensed Transact licence, per-client licence overrides, package imports.

Revision ID: 0004_transact
Revises: 0003_product
Create Date: 2026-11-29
"""

from pathlib import Path

from alembic import op

revision = "0004_transact"
down_revision = "0003_product"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "sql" / "0004_transact.sql"

ACTIVE = "gnosis_ctx_active()"
IN_TENANT = "tenant_id = ANY (gnosis_ctx_tenants())"
SHARED_WRITE = "(tenant_id IS NULL AND gnosis_ctx_can_write_shared())"


def _policies() -> list[str]:
    # package_import: mixed (shared imports + tenant imports); an immutable record (no UPDATE grant).
    read = f"{ACTIVE} AND (tenant_id IS NULL OR {IN_TENANT})"
    write = f"{ACTIVE} AND ({IN_TENANT} OR {SHARED_WRITE})"
    # licence_override: the client's own rows are readable; only platform administrators (shared write)
    # set or clear them.
    admin = f"{ACTIVE} AND gnosis_ctx_can_write_shared()"
    override_read = f"{ACTIVE} AND ({IN_TENANT} OR gnosis_ctx_can_write_shared())"
    return [
        "ALTER TABLE licence_override ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY licence_override_select ON licence_override FOR SELECT USING ({override_read})",
        f"CREATE POLICY licence_override_insert ON licence_override FOR INSERT WITH CHECK ({admin})",
        f"CREATE POLICY licence_override_update ON licence_override FOR UPDATE USING ({admin}) "
        f"WITH CHECK ({admin})",
        f"CREATE POLICY licence_override_delete ON licence_override FOR DELETE USING ({admin})",
        "GRANT SELECT, INSERT, UPDATE, DELETE ON licence_override TO gnosis_app",
        "ALTER TABLE package_import ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY package_import_select ON package_import FOR SELECT USING ({read})",
        f"CREATE POLICY package_import_insert ON package_import FOR INSERT WITH CHECK ({write})",
        "GRANT SELECT, INSERT ON package_import TO gnosis_app",
        "REVOKE ALL ON FUNCTION gnosis_effective_licence(uuid, uuid) FROM PUBLIC",
        "GRANT EXECUTE ON FUNCTION gnosis_effective_licence(uuid, uuid) TO gnosis_app",
    ]


def upgrade() -> None:
    raw = op.get_bind().connection.driver_connection  # psycopg 3 connection, same transaction
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))
        for stmt in _policies():
            cur.execute(stmt)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (expand/contract); see docs/architecture/11 §6")
