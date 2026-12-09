"""Assert the TRL 6 Locust CSV against the latency/failure SLA.

Usage:
    python scripts/check_locust_sla.py --prefix backups/locust_trl6 --max-p95-ms 25
    python scripts/check_locust_sla.py --prefix backups/locust_trl6_ml \
        --path /v1/infer --max-p95-ms 15
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path


def load_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--prefix", required=True, help="Locust --csv prefix without _stats.csv")
    parser.add_argument("--max-p95-ms", type=float, required=True)
    parser.add_argument("--max-failures", type=int, default=0)
    parser.add_argument("--max-failure-ratio", type=float, default=0.005)
    parser.add_argument(
        "--path",
        action="append",
        default=None,
        help="Only check these Locust request names (repeatable). Default: every row.",
    )
    args = parser.parse_args()

    stats_path = Path(f"{args.prefix}_stats.csv")
    if not stats_path.exists():
        print(f"FAIL: {stats_path} does not exist. Run the locust command first.")
        return 2

    rows = load_rows(stats_path)
    if not rows:
        print("FAIL: Locust stats CSV is empty.")
        return 2

    aggregate = next((row for row in rows if row.get("Name") == "Aggregated"), None)
    if aggregate is None:
        print("FAIL: Missing Aggregated row in Locust stats CSV.")
        return 2

    selected = [row for row in rows if row.get("Name") != "Aggregated"]
    if args.path:
        wanted = set(args.path)
        selected = [row for row in selected if row.get("Name") in wanted]
        missing = wanted.difference(row.get("Name") for row in selected)
        if missing:
            print(f"FAIL: Locust CSV has no rows for {sorted(missing)}")
            return 2
    if not selected:
        print("FAIL: No request rows selected.")
        return 2

    def _float(row: dict[str, str], key: str) -> float:
        try:
            return float(row.get(key) or 0.0)
        except ValueError:
            return 0.0

    failures: list[str] = []
    total_requests = 0
    total_failures = 0
    for row in selected:
        name = row.get("Name") or "<unnamed>"
        p95 = _float(row, "95%")
        request_count = int(_float(row, "Request Count"))
        failure_count = int(_float(row, "Failure Count"))
        total_requests += request_count
        total_failures += failure_count
        if p95 > args.max_p95_ms:
            failures.append(f"{name}: P95 {p95:.2f}ms exceeds {args.max_p95_ms}ms")
        ratio = (failure_count / request_count) if request_count else 0.0
        if failure_count > args.max_failures and ratio > args.max_failure_ratio:
            failures.append(
                f"{name}: {failure_count}/{request_count} failures ({ratio:.2%}) "
                f"exceed allowance {args.max_failure_ratio:.2%}"
            )

    ratio = (total_failures / total_requests) if total_requests else 0.0
    print(
        f"requests={total_requests} failures={total_failures} ({ratio:.3%}) "
        f"max_p95={args.max_p95_ms}ms aggregate_p95={_float(aggregate, '95%'):.2f}ms"
    )
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print("PASS: Locust SLA satisfied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
