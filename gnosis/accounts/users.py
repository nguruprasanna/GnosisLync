"""Account persistence. Administration runs in a shared-write request context (row-level security); login,
revocation checks and self-service password changes go through SECURITY DEFINER functions so the password
hash is never readable by the application role."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text

from gnosis.accounts.passwords import check_strength, hash_password, verify_password

USERNAME = r"^[a-z0-9][a-z0-9._@-]{1,63}$"


class AccountError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class LoginRecord:
    user_id: UUID
    username: str
    display_name: str
    is_admin: bool
    shared_write: bool
    human: bool
    roles: tuple[str, ...]
    token_version: int
    tenants: dict[str, UUID]


class NewUser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(pattern=USERNAME)
    display_name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    password: str = Field(min_length=10, max_length=200)
    is_admin: bool = False
    shared_write: bool = False
    human: bool = True
    roles: list[str] = Field(default_factory=list, max_length=50)
    tenant_ids: list[UUID] = Field(default_factory=list, max_length=200)


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    password: str | None = Field(default=None, min_length=10, max_length=200)
    is_admin: bool | None = None
    shared_write: bool | None = None
    roles: list[str] | None = Field(default=None, max_length=50)
    tenant_ids: list[UUID] | None = Field(default=None, max_length=200)
    active: bool | None = None
    revoke_tokens: bool = False


_USER_COLUMNS = (
    "user_id, username, display_name, email, is_admin, shared_write, human, roles, tenant_ids, active, "
    "token_version, created_at, last_login_at"
)


def lookup_login(conn: Connection, username: str, password: str) -> LoginRecord | None:
    """Return the account if the credentials are valid and the account is active."""
    row = conn.execute(text("SELECT * FROM gnosis_login_lookup(:u)"), {"u": username}).mappings().first()
    if row is None:
        # Spend comparable time so response timing does not reveal which usernames exist.
        verify_password(password, _DUMMY_HASH)
        return None
    if not verify_password(password, row["password_hash"]) or not row["active"]:
        return None
    return _record(row)


def login_record(conn: Connection, username: str) -> LoginRecord | None:
    """Current account state for token refresh (no password check; caller holds a valid token)."""
    row = conn.execute(text("SELECT * FROM gnosis_login_lookup(:u)"), {"u": username}).mappings().first()
    if row is None or not row["active"]:
        return None
    return _record(row)


def _record(row: Any) -> LoginRecord:
    tenants = row["tenants"] if isinstance(row["tenants"], dict) else json.loads(row["tenants"])
    return LoginRecord(
        user_id=row["user_id"],
        username=row["username"],
        display_name=row["display_name"],
        is_admin=row["is_admin"],
        shared_write=row["shared_write"],
        human=row["human"],
        roles=tuple(row["roles"]),
        token_version=row["token_version"],
        tenants={code: UUID(str(tid)) for code, tid in tenants.items()},
    )


_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


def record_login(conn: Connection, user_id: UUID) -> None:
    conn.execute(text("SELECT gnosis_record_login(:u)"), {"u": user_id})


def token_valid(conn: Connection, user_id: UUID, version: int) -> bool:
    return bool(
        conn.execute(text("SELECT gnosis_token_valid(:u, :v)"), {"u": user_id, "v": version}).scalar()
    )


def bootstrap_admin(
    conn: Connection, username: str, password: str, display_name: str = "Administrator"
) -> bool:
    check_strength(password)
    created: bool = conn.execute(
        text("SELECT gnosis_bootstrap_admin(:u, :d, :h)"),
        {"u": username, "d": display_name, "h": hash_password(password)},
    ).scalar_one()
    return created


def change_password(conn: Connection, username: str, current: str, new: str) -> None:
    record = lookup_login(conn, username, current)
    if record is None:
        raise AccountError("INVALID_CREDENTIALS", "current password is not correct")
    try:
        check_strength(new)
    except ValueError as exc:
        raise AccountError("WEAK_PASSWORD", str(exc)) from exc
    conn.execute(
        text("SELECT gnosis_change_password(:u, :h)"), {"u": record.user_id, "h": hash_password(new)}
    )


# ------------------------------------------------------------------------------------- administration
def list_users(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(text(f"SELECT {_USER_COLUMNS} FROM app_user ORDER BY username")).mappings()  # noqa: S608
    return [dict(r) for r in rows]


def get_user(conn: Connection, user_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {_USER_COLUMNS} FROM app_user WHERE user_id = :u"),  # noqa: S608 - fixed column list
        {"u": user_id},
    ).mappings().first()  # fmt: skip
    return dict(row) if row else None


def _check_roles(roles: list[str], known: frozenset[str]) -> None:
    unknown = sorted(set(roles) - known)
    if unknown:
        raise AccountError("UNKNOWN_ROLE", f"unknown role(s): {', '.join(unknown)}")


def create_user(conn: Connection, user: NewUser, known_roles: frozenset[str]) -> UUID:
    _check_roles(user.roles, known_roles)
    if conn.execute(text("SELECT 1 FROM app_user WHERE username = :u"), {"u": user.username}).first():
        raise AccountError("USERNAME_TAKEN", f"username {user.username!r} is already in use")
    user_id: UUID = conn.execute(
        text(
            "INSERT INTO app_user (username, display_name, email, password_hash, is_admin, shared_write, "
            "human, roles, tenant_ids) VALUES (:u, :d, :e, :h, :a, :sw, :hu, :r, :t) RETURNING user_id"
        ),
        {
            "u": user.username,
            "d": user.display_name,
            "e": user.email,
            "h": hash_password(user.password),
            "a": user.is_admin,
            "sw": user.shared_write or user.is_admin,
            "hu": user.human,
            "r": sorted(set(user.roles)),
            "t": [str(t) for t in dict.fromkeys(user.tenant_ids)],
        },
    ).scalar_one()
    return user_id


def update_user(conn: Connection, user_id: UUID, change: UserUpdate, known_roles: frozenset[str]) -> None:
    current = get_user(conn, user_id)
    if current is None:
        raise AccountError("NOT_FOUND", "user not found")
    sets: dict[str, Any] = {}
    if change.display_name is not None:
        sets["display_name"] = change.display_name
    if change.email is not None:
        sets["email"] = change.email or None
    if change.password is not None:
        sets["password_hash"] = hash_password(change.password)
    if change.roles is not None:
        _check_roles(change.roles, known_roles)
        sets["roles"] = sorted(set(change.roles))
    if change.tenant_ids is not None:
        sets["tenant_ids"] = [str(t) for t in dict.fromkeys(change.tenant_ids)]
    if change.active is not None:
        sets["active"] = change.active
    is_admin = current["is_admin"] if change.is_admin is None else change.is_admin
    shared = current["shared_write"] if change.shared_write is None else change.shared_write
    sets["is_admin"] = is_admin
    sets["shared_write"] = shared or is_admin
    assignments = ", ".join(
        f"{k} = CAST(:{k} AS uuid[])" if k == "tenant_ids" else f"{k} = :{k}" for k in sets
    )
    bump = (
        change.revoke_tokens
        or change.password is not None
        or change.active is False
        or change.roles is not None
        or change.tenant_ids is not None
        or change.is_admin is not None
        or change.shared_write is not None
    )
    if bump:
        assignments += ", token_version = token_version + 1"
    conn.execute(text(f"UPDATE app_user SET {assignments} WHERE user_id = :id"), {**sets, "id": user_id})  # noqa: S608 - column names are fixed above


def grant_tenant(conn: Connection, user_id: UUID, tenant_id: UUID) -> None:
    conn.execute(
        text(
            "UPDATE app_user SET tenant_ids = array_append(tenant_ids, CAST(:t AS uuid)) "
            "WHERE user_id = :u AND NOT (CAST(:t AS uuid) = ANY (tenant_ids))"
        ),
        {"t": tenant_id, "u": user_id},
    )
