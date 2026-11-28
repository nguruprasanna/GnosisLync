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
ADMIN_PASSWORD="$(rand 12)"
BIND="127.0.0.1"
[[ "${1:-}" == "--lan" ]] && BIND="0.0.0.0"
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
ENV
echo "Wrote .env (mode 600)."
echo
echo "  First administrator:  admin / ${ADMIN_PASSWORD}"
echo "  (also in .env as GNOSIS_ADMIN_PASSWORD; change it after first sign-in)"
echo
echo "Next:  docker compose up -d --build   then open http://${BIND/0.0.0.0/<this-host>}:8080"
