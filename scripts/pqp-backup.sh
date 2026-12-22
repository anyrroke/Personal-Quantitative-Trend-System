#!/usr/bin/env bash
# Encrypted backup of the LOCAL application database (never the production database pqp).
#   ./scripts/pqp-backup.sh keygen            # once: creates the age key pair (keep an OFFLINE copy
#                                             #  of keys/identity.txt; it is never needed to back up)
#   ./scripts/pqp-backup.sh create | verify FILE | restore FILE TARGET_DB | prune [--yes]
source "$(dirname "$0")/lib/pqp-common.sh"
pqp_require age age-keygen pg_dump pg_restore
pqp_dirs
PY="$PQP_REPO/.venv/bin/python"
PQP_API_APP_DATABASE_URL="$(pqp_app_db_url)"; export PQP_API_APP_DATABASE_URL
cmd="${1:-}"; shift || true
if [ "${PQP_MODE:-native}" = "docker" ] && [ "$cmd" != keygen ]; then
  pqp_fail "Docker mode: run pg_dump inside the db container (USER_GUIDE.md, 'Backup in Docker mode'); this path is NOT yet tested because Docker could not be started on this machine"
fi
case "$cmd" in
  keygen)
    [ -f "$PQP_KEYS/identity.txt" ] && pqp_fail "key already exists (never overwritten): $PQP_KEYS/identity.txt"
    (umask 077 && age-keygen -o "$PQP_KEYS/identity.txt" 2>/dev/null)
    age-keygen -y "$PQP_KEYS/identity.txt" >"$PQP_HOME/recipients.txt"
    chmod 600 "$PQP_KEYS/identity.txt" "$PQP_HOME/recipients.txt"
    pqp_info "key pair created; copy $PQP_KEYS/identity.txt to OFFLINE storage, then it may be removed from this machine";;
  create) exec "$PY" -m pqp.ops.backup create --out "$PQP_BACKUPS" --recipients "$PQP_HOME/recipients.txt";;
  verify) exec "$PY" -m pqp.ops.backup verify --backup "$1" --identity "${PQP_IDENTITY:-$PQP_KEYS/identity.txt}";;
  restore)
    target="${2:?usage: restore FILE NEW_EMPTY_DB_NAME}"
    case "$target" in *[!a-z0-9_]*|"") pqp_fail "restore target must match [a-z0-9_]+";; esac
    case "$target" in pqp|pqp_test|"$PQP_APP_DB") pqp_fail "refusing restore target '$target' (use a NEW empty database)";; esac
    createdb -h "$PQP_PG_SOCK" -p "$PQP_PG_PORT" -U "$PQP_PG_USER" "$target"
    PQP_RESTORE_URL="postgresql+psycopg://$PQP_PG_USER@/$target?host=$PQP_PG_SOCK"; export PQP_RESTORE_URL
    exec "$PY" -m pqp.ops.backup restore --backup "$1" --identity "${PQP_IDENTITY:-$PQP_KEYS/identity.txt}" --target-url-env PQP_RESTORE_URL;;
  prune) exec "$PY" -m pqp.ops.backup prune --out "$PQP_BACKUPS" --keep "${PQP_BACKUP_KEEP:-14}" "$@";;
  *) pqp_fail "usage: pqp-backup.sh keygen|create|verify FILE|restore FILE NEW_DB|prune [--yes]";;
esac
