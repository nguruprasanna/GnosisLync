#!/bin/sh
# Container entrypoint. Commands:
#   serve          run the API + Studio on :8080 (default)
#   migrate        apply database migrations (needs GNOSIS_MIGRATION_DATABASE_URL, the schema-owner URL)
#   create-admin   create an administrator: create-admin <username> [display name]  (password from stdin)
#   shell          start a shell
set -eu

wait_for_db() {
  url="$1"
  python - "$url" <<'PY'
import sys, time
from sqlalchemy import create_engine, text
url = sys.argv[1]
for attempt in range(60):
    try:
        with create_engine(url).connect() as c:
            c.execute(text("SELECT 1"))
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        print(f"waiting for database ({exc.__class__.__name__})", file=sys.stderr)
        time.sleep(2)
sys.exit("database not reachable")
PY
}

cmd="${1:-serve}"
[ $# -gt 0 ] && shift
case "$cmd" in
  serve)
    : "${GNOSIS_DATABASE_URL:?GNOSIS_DATABASE_URL is required}"
    : "${GNOSIS_JWT_HS256_SECRET:?GNOSIS_JWT_HS256_SECRET is required (32+ characters)}"
    wait_for_db "$GNOSIS_DATABASE_URL"
    exec uvicorn gnosis_api.main:app --host 0.0.0.0 --port 8080 --proxy-headers \
      --forwarded-allow-ips "${GNOSIS_FORWARDED_ALLOW_IPS:-127.0.0.1}" --no-server-header "$@"
    ;;
  migrate)
    : "${GNOSIS_MIGRATION_DATABASE_URL:?GNOSIS_MIGRATION_DATABASE_URL is required}"
    wait_for_db "$GNOSIS_MIGRATION_DATABASE_URL"
    exec alembic upgrade head
    ;;
  create-admin)
    exec python -m gnosis_api.cli create-admin "$@"
    ;;
  shell)
    exec /bin/sh "$@"
    ;;
  *)
    exec "$cmd" "$@"
    ;;
esac
