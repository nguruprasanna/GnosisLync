#!/usr/bin/env bash
# Local test drive: dev Postgres + migrations + demo data + API with the browser console.
# DEV ONLY. Usage: scripts/test-drive.sh [--reset] [--lan]
#   --reset   wipe the dev database first
#   --lan     listen on all interfaces (0.0.0.0) so other machines can open the Studio.
#             Same as GNOSIS_HOST=0.0.0.0. Default: 127.0.0.1 (this machine only).
# Ctrl+C stops the API; Postgres keeps running and stays bound to localhost either way.
set -euo pipefail
cd "$(dirname "$0")/.."
COMPOSE="docker compose -f deploy/dev/docker-compose.yml"
PORT="${GNOSIS_PORT:-58080}"
HOST="${GNOSIS_HOST:-127.0.0.1}"
RESET=false

for arg in "$@"; do
  case "$arg" in
    --reset) RESET=true ;;
    --lan) HOST=0.0.0.0 ;;
    *) echo "unknown option: $arg (use --reset and/or --lan)" >&2; exit 2 ;;
  esac
done

if $RESET; then
  echo "Resetting the dev database…"
  $COMPOSE down -v --remove-orphans >/dev/null 2>&1 || true
fi

echo "Starting Postgres (localhost:55432)…"
$COMPOSE up -d postgres >/dev/null
for _ in $(seq 1 60); do
  $COMPOSE exec -T postgres pg_isready -U gnosis_owner -d gnosis >/dev/null 2>&1 && break
  sleep 1
done

echo "Applying migrations…"
GNOSIS_MIGRATION_DATABASE_URL=postgresql+psycopg://gnosis_owner:dev-only-owner@localhost:55432/gnosis \
  uv run --quiet alembic upgrade head

echo "Loading demo data…"
uv run --quiet python scripts/demo.py seed | head -1

export GNOSIS_DEV_MODE=true
export GNOSIS_JWT_HS256_SECRET="${GNOSIS_JWT_HS256_SECRET:-$(openssl rand -hex 32)}"
echo
case "$HOST" in
  127.0.0.1|localhost|::1)
    echo "  Studio preview:  http://127.0.0.1:${PORT}/studio"
    echo "  API docs:        http://127.0.0.1:${PORT}/docs"
    ;;
  *)
    echo "  WARNING: listening on ${HOST}:${PORT}. Anyone who can reach this port can mint demo"
    echo "  tokens via /dev/token and act as any persona. If this machine has a public IP, that"
    echo "  means the whole internet unless a firewall blocks port ${PORT}. Demo data only."
    echo "  Safer for a remote server: run without --lan and use an SSH tunnel:"
    echo "    ssh -L ${PORT}:127.0.0.1:${PORT} <user>@<this-server>   then open http://127.0.0.1:${PORT}/studio"
    echo
    for ip in $(hostname -I 2>/dev/null || true); do
      [[ "$ip" == *:* ]] && continue   # skip IPv6 for readability
      echo "  Studio preview:  http://${ip}:${PORT}/studio"
    done
    echo "  (on this machine also http://127.0.0.1:${PORT}/studio)"
    ;;
esac
echo "  Ctrl+C to stop."
echo
exec uv run --quiet uvicorn gnosis_api.main:app --host "$HOST" --port "$PORT"
