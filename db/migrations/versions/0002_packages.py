"""Knowledge packages: build/publish/withdraw bookkeeping, state machine and immutability guards.

Revision ID: 0002_packages
Revises: 0001_core
Create Date: 2026-11-25
"""

from pathlib import Path

from alembic import op

revision = "0002_packages"
down_revision = "0001_core"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "sql" / "0002_packages.sql"


def upgrade() -> None:
    raw = op.get_bind().connection.driver_connection  # psycopg 3 connection, same transaction
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (expand/contract); see docs/architecture/11 §6")
