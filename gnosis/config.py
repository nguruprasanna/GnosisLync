"""Runtime settings (environment variables prefixed GNOSIS_)."""

import base64
import binascii
import json
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GNOSIS_")

    # Application role connection (member of gnosis_app; never the schema owner).
    database_url: str = "postgresql+psycopg://gnosis_api:dev-only@localhost:55432/gnosis"
    # Token signing for local accounts (and dev/test tokens). At least 32 characters.
    # A later phase adds OIDC/JWKS verification against the Svarm IdP behind the same TokenVerifier protocol.
    jwt_hs256_secret: SecretStr | None = None
    jwt_audience: str = "gnosislync"
    jwt_issuer: str = "gnosislync-dev"
    token_ttl_hours: int = 12
    # Versioned role profiles (docs/architecture/04 §2).
    roles_dir: Path = Path(__file__).resolve().parents[1] / "roles"
    # Local test drive only (dev personas, token minting, /studio). Refused unless the DB is on localhost.
    dev_mode: bool = False

    # First start: create this administrator if there are no accounts yet.
    bootstrap_admin_username: str | None = None
    bootstrap_admin_password: SecretStr | None = None

    # Uploaded documents, extracted text and discovery snapshots (a mounted volume in containers).
    data_dir: Path = Path(__file__).resolve().parents[1] / ".data"
    # Encrypts stored source connection strings (Fernet key or any passphrase of 32+ characters).
    secret_key: SecretStr | None = None
    max_upload_mb: int = 25

    # Optional AI assistance for chat and document extraction. "none" uses the built-in rule-based
    # extractor. "anthropic" uses Claude (needs ANTHROPIC_API_KEY); it is only used for documents whose
    # licence allows external LLM processing.
    llm_provider: Literal["none", "anthropic"] = "none"
    llm_model: str = "claude-opus-5-5"

    # Package distribution (signed gnosis.bundle/1 exports and imports).
    # Base64 of the 32-byte Ed25519 private key seed this instance signs exports with. Only the Svarm
    # publisher instance has one (empty: this instance does not export).
    signing_key: SecretStr | None = None
    # Name this instance signs as.
    publisher_name: str = "svarm"
    # Publishers whose bundles this instance accepts: a JSON object mapping a publisher name to one base64 raw
    # Ed25519 public key or a list of them (several keys while a signing key is rotated):
    # {"svarm": ["<new key>", "<old key>"]}. Empty: imports are refused.
    trusted_publishers: str = ""

    def trusted_publisher_keys(self) -> dict[str, list[str]]:
        if not self.trusted_publishers.strip():
            return {}
        try:
            parsed = json.loads(self.trusted_publishers)
        except json.JSONDecodeError as exc:
            raise ValueError("GNOSIS_TRUSTED_PUBLISHERS is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise ValueError("GNOSIS_TRUSTED_PUBLISHERS must be a JSON object: name -> key or [keys]")
        out: dict[str, list[str]] = {}
        for name, keys in parsed.items():
            listed = [keys] if isinstance(keys, str) else keys
            if not isinstance(listed, list) or not all(isinstance(k, str) for k in listed):
                raise ValueError(
                    f"GNOSIS_TRUSTED_PUBLISHERS[{name!r}] must be a base64 key or a list of keys"
                )
            for key in listed:
                try:
                    raw = base64.b64decode(key, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError(f"GNOSIS_TRUSTED_PUBLISHERS[{name!r}]: a key is not base64") from exc
                if len(raw) != 32:
                    raise ValueError(
                        f"GNOSIS_TRUSTED_PUBLISHERS[{name!r}]: a key is not a 32-byte Ed25519 key"
                    )
            out[str(name)] = listed
        return out

    def signing_seed(self) -> str | None:
        value = self.signing_key.get_secret_value().strip() if self.signing_key else ""
        return value or None
