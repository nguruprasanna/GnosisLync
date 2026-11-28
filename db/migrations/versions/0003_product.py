"""Product readiness: catalogues, local accounts, capture drafts (inbox), document metadata.

Revision ID: 0003_product
Revises: 0002_packages
Create Date: 2026-11-28
"""

from pathlib import Path

from alembic import op

revision = "0003_product"
down_revision = "0002_packages"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "sql" / "0003_product.sql"

ACTIVE = "gnosis_ctx_active()"
IN_TENANT = "tenant_id = ANY (gnosis_ctx_tenants())"
SHARED_WRITE = "(tenant_id IS NULL AND gnosis_ctx_can_write_shared())"
USER_COLUMNS = (
    "user_id, username, display_name, email, is_admin, shared_write, human, roles, tenant_ids, active, "
    "token_version, created_at, last_login_at"
)
FUNCTIONS = [
    "gnosis_login_lookup(text)",
    "gnosis_token_valid(uuid, int)",
    "gnosis_record_login(uuid)",
    "gnosis_bootstrap_admin(text, text, text)",
    "gnosis_change_password(uuid, text)",
    "gnosis_tenant_code_taken(text)",
]


def _policies() -> list[str]:
    s: list[str] = []
    # knowledge_domain: catalogue (read by any context, written by shared writers)
    write = f"{ACTIVE} AND gnosis_ctx_can_write_shared()"
    s += [
        "ALTER TABLE knowledge_domain ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY knowledge_domain_select ON knowledge_domain FOR SELECT USING ({ACTIVE})",
        f"CREATE POLICY knowledge_domain_insert ON knowledge_domain FOR INSERT WITH CHECK ({write})",
        f"CREATE POLICY knowledge_domain_update ON knowledge_domain FOR UPDATE USING ({write}) "
        f"WITH CHECK ({write})",
        "GRANT SELECT, INSERT, UPDATE ON knowledge_domain TO gnosis_app",
    ]
    # capture_draft: mixed (tenant drafts + shared drafts for shared writers)
    read = f"{ACTIVE} AND ({IN_TENANT} OR {SHARED_WRITE})"
    mixed_write = f"{ACTIVE} AND ({IN_TENANT} OR {SHARED_WRITE})"
    s += [
        "ALTER TABLE capture_draft ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY capture_draft_select ON capture_draft FOR SELECT USING ({read})",
        f"CREATE POLICY capture_draft_insert ON capture_draft FOR INSERT WITH CHECK ({mixed_write})",
        f"CREATE POLICY capture_draft_update ON capture_draft FOR UPDATE USING ({mixed_write}) "
        f"WITH CHECK ({mixed_write})",
        "GRANT SELECT, INSERT, UPDATE ON capture_draft TO gnosis_app",
    ]
    # app_user: administrators only (shared-write context); the password hash is never selectable.
    s += [
        "ALTER TABLE app_user ENABLE ROW LEVEL SECURITY",
        f"CREATE POLICY app_user_select ON app_user FOR SELECT USING ({write})",
        f"CREATE POLICY app_user_insert ON app_user FOR INSERT WITH CHECK ({write})",
        f"CREATE POLICY app_user_update ON app_user FOR UPDATE USING ({write}) WITH CHECK ({write})",
        f"GRANT SELECT ({USER_COLUMNS}) ON app_user TO gnosis_app",
        "GRANT INSERT, UPDATE ON app_user TO gnosis_app",
    ]
    for fn in FUNCTIONS:
        s.append(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        s.append(f"GRANT EXECUTE ON FUNCTION {fn} TO gnosis_app")
    return s


def upgrade() -> None:
    raw = op.get_bind().connection.driver_connection  # psycopg 3 connection, same transaction
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))
        for stmt in _policies():
            cur.execute(stmt)


def downgrade() -> None:
    raise NotImplementedError("Forward-only migrations (expand/contract); see docs/architecture/11 §6")
