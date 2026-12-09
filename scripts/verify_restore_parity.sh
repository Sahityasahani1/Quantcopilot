#!/usr/bin/env bash
# Compare row counts between a source and a restored PostgreSQL database.
#
#   SOURCE_DB=quantcopilot TARGET_DB=quantcopilot_restore \
#     ./scripts/verify_restore_parity.sh
set -euo pipefail

PGHOST="${POSTGRES_SERVER:-localhost}"
PGPORT="${POSTGRES_PORT:-5432}"
PGUSER="${POSTGRES_USER:-postgres}"
export PGPASSWORD="${POSTGRES_PASSWORD:-postgres}"

SOURCE_DB="${SOURCE_DB:?set SOURCE_DB}"
TARGET_DB="${TARGET_DB:?set TARGET_DB}"
TABLES="${TABLES:-users accounts user_risk_settings orders executions account_positions audit_events broker_credentials}"

count_rows() {
  local db="$1" table="$2"
  psql -h "${PGHOST}" -p "${PGPORT}" -U "${PGUSER}" -d "${db}" -tAc \
    "SELECT count(*) FROM ${table}" 2>/dev/null || echo "missing"
}

status=0
printf '%-24s %12s %12s\n' "table" "${SOURCE_DB}" "${TARGET_DB}"
for table in ${TABLES}; do
  src="$(count_rows "${SOURCE_DB}" "${table}")"
  dst="$(count_rows "${TARGET_DB}" "${table}")"
  if [[ "${src}" != "${dst}" ]]; then
    status=1
    printf '%-24s %12s %12s  MISMATCH\n' "${table}" "${src}" "${dst}"
  else
    printf '%-24s %12s %12s\n' "${table}" "${src}" "${dst}"
  fi
done

if [[ "${status}" -ne 0 ]]; then
  echo "FAIL: row-count parity mismatch"
  exit 1
fi
echo "PASS: row-count parity"
