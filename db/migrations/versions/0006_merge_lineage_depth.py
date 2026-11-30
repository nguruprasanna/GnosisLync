"""The merge-lineage walk reports when it reaches its depth limit (fails closed).

Revision ID: 0006_merge_lineage_depth
Revises: 0005_trusted_publishers
Create Date: 2026-11-30
"""

from pathlib import Path

from alembic import op

revision = "0006_merge_lineage_depth"
down_revision = "0005_trusted_publishers"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "sql" / "0006_merge_lineage_depth.sql"

GRANTS = [
    "REVOKE ALL ON FUNCTION gnosis_merged_into(uuid[]) FROM PUBLIC",
    "GRANT EXECUTE ON FUNCTION gnosis_merged_into(uuid[]) TO gnosis_app",
]


def upgrade() -> None:
    raw = op.get_bind().connection.driver_connection  # psycopg 3 connection, same transaction
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))
        for stmt in GRANTS:
            cur.execute(stmt)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (expand/contract); see docs/architecture/11 §6")
