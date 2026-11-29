#!/usr/bin/env bash
# One-time setup for the container stack: writes .env with generated secrets (if it does not exist yet)
# and prints the first administrator's credentials. Then: docker compose up -d --build
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .env ]]; then
  echo ".env already exists; leaving it unchanged."
  exit 0
fi
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
# Ed25519 signing key for package exports (publisher only): base64 of a random 32-byte seed.
seed() { python3 -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"; }
ADMIN_PASSWORD="$(rand 12)"
BIND="127.0.0.1"
SIGNING_KEY=""
# --lan: listen on all interfaces. --publisher: this is the Svarm publisher instance that signs package
# exports; client installations never get a signing key (they only trust Svarm's public keys).
for arg in "$@"; do
  case "$arg" in
    --lan) BIND="0.0.0.0" ;;
    --publisher) SIGNING_KEY="$(seed)" ;;
    *) echo "unknown option: $arg (use --lan, --publisher)"; exit 2 ;;
  esac
done
umask 077
cat > .env <<ENV
GNOSIS_OWNER_DB_PASSWORD=$(rand 24)
GNOSIS_API_DB_PASSWORD=$(rand 24)
GNOSIS_JWT_SECRET=$(rand 48)
GNOSIS_SECRET_KEY=$(rand 48)
GNOSIS_ADMIN_USERNAME=admin
GNOSIS_ADMIN_PASSWORD=${ADMIN_PASSWORD}
GNOSIS_BIND=${BIND}
GNOSIS_PORT=8080
GNOSIS_SAMPLE_BANK=true
GNOSIS_LLM_PROVIDER=none
GNOSIS_LLM_MODEL=claude-opus-5-5
ANTHROPIC_API_KEY=
GNOSIS_SIGNING_KEY=${SIGNING_KEY}
GNOSIS_PUBLISHER_NAME=svarm
GNOSIS_TRUSTED_PUBLISHERS=
ENV
echo "Wrote .env (mode 600)."
if [[ -n "$SIGNING_KEY" ]]; then
  echo "Publisher instance: GNOSIS_SIGNING_KEY generated. Its public key is shown on the Packages page"
  echo "(or GET /v1/distribution/publisher); give that public key, never the signing key, to clients."
fi
echo
echo "  First administrator:  admin / ${ADMIN_PASSWORD}"
echo "  (also in .env as GNOSIS_ADMIN_PASSWORD; change it after first sign-in)"
echo
echo "Next:  docker compose up -d --build   then open http://${BIND/0.0.0.0/<this-host>}:8080"
