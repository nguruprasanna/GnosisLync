"""Trusted publishers managed in the web app; licence lineage across merged entities.

Revision ID: 0005_trusted_publishers
Revises: 0004_transact
Create Date: 2026-11-29
"""

from pathlib import Path

from alembic import op

revision = "0005_trusted_publishers"
down_revision = "0004_transact"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "sql" / "0005_trusted_publishers.sql"

ACTIVE = "gnosis_ctx_active()"


def _policies() -> list[str]:
    # trusted_publisher: platform-wide; only shared writers (platform administrators) read or write it.
    # No DELETE grant or policy: rows are revoked, never removed.
    admin = f"{ACTIVE} AND gnosis_ctx_can_write_shared()"
    return [
        "ALTER TABLE trusted_publisher ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY trusted_publisher_select ON trusted_publisher FOR SELECT USING ({admin})",
        f"CREATE POLICY trusted_publisher_insert ON trusted_publisher FOR INSERT WITH CHECK ({admin})",
        f"CREATE POLICY trusted_publisher_update ON trusted_publisher FOR UPDATE USING ({admin}) "
        f"WITH CHECK ({admin})",
        "GRANT SELECT, INSERT, UPDATE ON trusted_publisher TO gnosis_app",
        "REVOKE ALL ON FUNCTION gnosis_merged_into(uuid[]) FROM PUBLIC",
        "GRANT EXECUTE ON FUNCTION gnosis_merged_into(uuid[]) TO gnosis_app",
    ]


def upgrade() -> None:
    raw = op.get_bind().connection.driver_connection  # psycopg 3 connection, same transaction
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))
        for stmt in _policies():
            cur.execute(stmt)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (expand/contract); see docs/architecture/11 §6")
