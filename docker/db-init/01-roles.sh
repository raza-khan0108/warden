#!/bin/sh
# Runs ONLY on a fresh Postgres volume (docker-entrypoint-initdb.d). Creates the least-privilege
# runtime role; table grants come from alembic migration 0012 (run as the owner role).
# Existing volumes get the role from migration 0012 instead. The password is read from the
# environment (compose interpolates it from the untracked project .env), never from git.
set -eu
: "${WARDEN_APP_DB_PASSWORD:?WARDEN_APP_DB_PASSWORD must be set}"
APP_USER="${WARDEN_APP_DB_USER:-warden_app}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_user="$APP_USER" -v app_pw="$WARDEN_APP_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD %L',
              :'app_user', :'app_pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec
SQL
