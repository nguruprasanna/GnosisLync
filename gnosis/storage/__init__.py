"""Object storage for uploaded documents and snapshots, and the local secret store for source credentials."""

from gnosis.storage.objects import ObjectStore
from gnosis.storage.secrets import SecretStore, SecretStoreError

__all__ = ["ObjectStore", "SecretStore", "SecretStoreError"]
