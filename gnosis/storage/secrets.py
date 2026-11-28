"""Local secret store for source connection strings.

The database only ever holds a reference (``vault://local/<id>``, enforced by a CHECK constraint); the
secret itself is encrypted with Fernet under ``GNOSIS_SECRET_KEY`` and written to ``<data_dir>/secrets``.
A HashiCorp Vault implementation can replace this class behind ``put``/``get``.
"""

from __future__ import annotations

import base64
import hashlib
import os
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class SecretStoreError(RuntimeError):
    pass


def _fernet(key: str) -> Fernet:
    try:
        return Fernet(key.encode())
    except ValueError:
        if len(key) < 32:
            raise SecretStoreError(
                "GNOSIS_SECRET_KEY must be a Fernet key or at least 32 characters"
            ) from None
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


class SecretStore:
    PREFIX = "vault://local/"

    def __init__(self, data_dir: Path, key: str | None) -> None:
        self._dir = data_dir / "secrets"
        self._fernet = _fernet(key) if key else None

    def _require(self) -> Fernet:
        if self._fernet is None:
            raise SecretStoreError("GNOSIS_SECRET_KEY is not configured; cannot store connection secrets")
        return self._fernet

    def put(self, value: str) -> str:
        token = self._require().encrypt(value.encode())
        ref = uuid.uuid4().hex
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._dir / ref
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(token)
        return self.PREFIX + ref

    def get(self, ref: str) -> str:
        if not ref.startswith(self.PREFIX):
            raise SecretStoreError(f"unsupported secret reference {ref!r}")
        name = ref.removeprefix(self.PREFIX)
        if not name.isalnum():
            raise SecretStoreError("invalid secret reference")
        try:
            return self._require().decrypt((self._dir / name).read_bytes()).decode()
        except FileNotFoundError:
            raise SecretStoreError("secret not found") from None
        except InvalidToken:
            raise SecretStoreError("secret cannot be decrypted with the configured key") from None
