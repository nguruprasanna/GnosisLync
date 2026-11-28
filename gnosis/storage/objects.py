"""Content-addressed file store under ``<data_dir>/objects``. Object keys look like ``file://objects/ab/abcd…``.

A filesystem volume is enough for a single-node deployment; an S3/MinIO implementation can replace this
class behind the same three methods.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


class ObjectStore:
    PREFIX = "file://objects/"

    def __init__(self, data_dir: Path) -> None:
        self._root = (data_dir / "objects").resolve()

    def put(self, data: bytes, suffix: str = "") -> tuple[str, bytes]:
        """Store ``data``; returns (object_key, sha256). Idempotent for identical content."""
        digest = hashlib.sha256(data).digest()
        name = digest.hex() + "".join(c for c in suffix if c.isalnum() or c == ".")[:16]
        path = self._root / name[:2] / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return f"{self.PREFIX}{name[:2]}/{name}", digest

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def _path(self, key: str) -> Path:
        if not key.startswith(self.PREFIX):
            raise ValueError(f"not a local object key: {key!r}")
        path = (self._root / key.removeprefix(self.PREFIX)).resolve()
        if self._root not in path.parents:
            raise ValueError("object key escapes the store")
        return path
