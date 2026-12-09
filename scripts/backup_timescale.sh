#!/usr/bin/env bash
# TimescaleDB/PostgreSQL backup + disposable restore drill (TRL 6 workstream 5).
#
# Backup:
#   ./scripts/backup_timescale.sh
#
# Restore the newest dump into a throwaway database (requires confirmation env):
#   ALLOW_DESTRUCTIVE_RESTORE=1 RESTORE_DB=quantcopilot_restore \
#     ./scripts/backup_timescale.sh restore backups/quantcopilot_<ts>.sql.gz
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
PGHOST="${POSTGRES_SERVER:-localhost}"
PGPORT="${POSTGRES_PORT:-5432}"
PGUSER="${POSTGRES_USER:-postgres}"
PGDATABASE="${POSTGRES_DB:-quantcopilot}"
export PGPASSWORD="${POSTGRES_PASSWORD:-postgres}"

MODE="${1:-backup}"

if [[ "${MODE}" == "restore" ]]; then
  DUMP_FILE="${2:?usage: backup_timescale.sh restore <dump.sql.gz>}"
  TARGET_DB="${RESTORE_DB:?set RESTORE_DB to a disposable database name}"
  [[ -f "${DUMP_FILE}" ]] || { echo "Dump not found: ${DUMP_FILE}" >&2; exit 1; }
  if [[ "${ALLOW_DESTRUCTIVE_RESTORE:-0}" == "1" ]]; then
    dropdb -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" --if-exists "${TARGET_DB}"
  fi
  createdb -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" "${TARGET_DB}"
  gunzip -c "${DUMP_FILE}" | pg_restore \
    -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" \
    -d "${TARGET_DB}" --no-owner --clean --if-exists
  echo "Restored ${DUMP_FILE} into ${TARGET_DB}"
  exit 0
fi

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/quantcopilot_${TIMESTAMP}.sql.gz"
mkdir -p "${BACKUP_DIR}"

pg_dump -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" -d "${PGDATABASE}" \
  -Fc --no-owner | gzip > "${OUT_FILE}"

# Fail immediately if the archive is not a readable pg_dump payload.
gunzip -c "${OUT_FILE}" | pg_restore --list > /dev/null

sha256sum "${OUT_FILE}" >> "${OUT_FILE}.sha256"
ls -lh "${OUT_FILE}"
