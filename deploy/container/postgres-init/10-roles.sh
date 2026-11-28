#!/bin/sh
# Runs once, when the database volume is first created. The application connects as gnosis_api, a member of
# gnosis_app: no BYPASSRLS, owns nothing, so row-level security always applies.
set -eu
: "${GNOSIS_API_DB_PASSWORD:?set GNOSIS_API_DB_PASSWORD}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v api_password="$GNOSIS_API_DB_PASSWORD" <<'SQL'
CREATE ROLE gnosis_app NOLOGIN NOBYPASSRLS;
CREATE ROLE gnosis_api LOGIN NOBYPASSRLS PASSWORD :'api_password' IN ROLE gnosis_app;
SQL
