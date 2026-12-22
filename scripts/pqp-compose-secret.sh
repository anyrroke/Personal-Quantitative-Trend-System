#!/usr/bin/env bash
# Docker mode only: create the application database password and URL secret files under
# $PQP_HOME/secrets (0600). Never prints them; never overwrites existing files.
source "$(dirname "$0")/lib/pqp-common.sh"
pqp_require openssl
umask 077
mkdir -p "$PQP_HOME/secrets"; chmod 700 "$PQP_HOME/secrets"
pw_file="$PQP_HOME/secrets/db_password"; url_file="$PQP_HOME/secrets/app_db_url"
[ -e "$pw_file" ] && pqp_fail "secret exists (never overwritten): $pw_file"
pw="$(openssl rand -hex 24)"
printf '%s' "$pw" >"$pw_file"
printf 'postgresql+psycopg://pqp_local:%s@db:5432/pqp_local_app' "$pw" >"$url_file"
chmod 600 "$pw_file" "$url_file"
pqp_info "secrets created in $PQP_HOME/secrets (not printed)"
