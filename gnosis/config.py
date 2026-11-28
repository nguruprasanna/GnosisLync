"""Runtime settings (environment variables prefixed GNOSIS_)."""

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
