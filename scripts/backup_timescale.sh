#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/quantcopilot_${TIMESTAMP}.sql.gz"
mkdir -p "${BACKUP_DIR}"

PGHOST="${POSTGRES_SERVER:-localhost}"
PGPORT="${POSTGRES_PORT:-5432}"
PGUSER="${POSTGRES_USER:-postgres}"
PGDATABASE="${POSTGRES_DB:-quantcopilot}"

export PGPASSWORD="${POSTGRES_PASSWORD:-postgres}"
pg_dump -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" -d "${PGDATABASE}" -Fc | gzip > "${OUT_FILE}"
ls -lh "${OUT_FILE}"
