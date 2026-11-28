"""Operator commands, run inside the container (``gnosis-entrypoint create-admin`` or ``python -m``).

python -m gnosis_api.cli create-admin <username> [display name]   password from stdin or prompt
python -m gnosis_api.cli reset-password <username>                 password from stdin or prompt
"""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import text

from gnosis.accounts import NewUser, UserUpdate, create_user, update_user
from gnosis.accounts.passwords import check_strength
from gnosis.config import Settings
from gnosis.context import Principal, Purpose, RequestContext
from gnosis.context.db import make_engine, tenant_transaction
from gnosis.roles import RoleRegistry

OPERATOR = RequestContext.build(
    Principal(subject="system:operator-cli", tenant_ids=frozenset(), can_write_shared=True),
    None,
    Purpose.KNOWLEDGE_ADMIN,
)


def _password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password: ")
        if first != getpass.getpass("Repeat password: "):
            sys.exit("Passwords do not match.")
        return first
    return sys.stdin.readline().rstrip("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gnosis_api.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin", help="create an administrator account")
    c.add_argument("username")
    c.add_argument("display_name", nargs="?", default=None)
    r = sub.add_parser("reset-password", help="set a new password (and revoke the user's tokens)")
    r.add_argument("username")
    args = parser.parse_args(argv)

    settings = Settings()
    password = _password()
    try:
        check_strength(password)
    except ValueError as exc:
        sys.exit(str(exc))
    engine = make_engine(settings.database_url)
    roles = RoleRegistry.load(settings.roles_dir)
    with tenant_transaction(engine, OPERATOR) as conn:
        if args.cmd == "create-admin":
            create_user(
                conn,
                NewUser(
                    username=args.username.lower(),
                    display_name=args.display_name or args.username,
                    password=password,
                    is_admin=True,
                    shared_write=True,
                    roles=[r for r in ("knowledge_steward", "senior_knowledge_reviewer") if r in roles.ids()],
                ),
                roles.ids(),
            )
            print(f"Administrator {args.username!r} created.")
        else:
            user_id = conn.execute(
                text("SELECT user_id FROM app_user WHERE username = :u"), {"u": args.username.lower()}
            ).scalar()
            if user_id is None:
                sys.exit(f"No user {args.username!r}.")
            update_user(conn, user_id, UserUpdate(password=password, active=True), roles.ids())
            print(f"Password for {args.username!r} reset; existing tokens revoked.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
