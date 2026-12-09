"""Shadow retraining & canary promotion orchestrator (Phase 4 P4-06)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict

from ml_service.eval_oos import CHECKPOINTS_DIR, REPORT_PATH
from ml_service.tests.test_model_gates import locked_checks

SHADOW_REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "shadow_promotion_report.json")


def evaluate_shadow_promotion(
    baseline_report_path: str = REPORT_PATH,
    candidate_report_path: str = REPORT_PATH,
    out_path: str = SHADOW_REPORT_PATH,
) -> Dict[str, Any]:
    """Compare candidate shadow metrics against active production metrics before promotion."""
    if not os.path.exists(candidate_report_path):
        raise FileNotFoundError(f"Missing candidate OOS report at {candidate_report_path}")

    with open(candidate_report_path, "r", encoding="utf-8") as fh:
        candidate = json.load(fh)
    baseline = {}
    if os.path.exists(baseline_report_path):
        with open(baseline_report_path, "r", encoding="utf-8") as fh:
            baseline = json.load(fh)

    checks = locked_checks(candidate)
    all_gates_ok = all(ok for _, ok, _ in checks)

    cand_ic = float(candidate.get("horizons", {}).get("h20", {}).get("daily_mean_ic", 0.0))
    base_ic = float(baseline.get("horizons", {}).get("h20", {}).get("daily_mean_ic", 0.0))
    cand_sharpe = float(candidate.get("drl_oos_portfolio", {}).get("sharpe_annual", 0.0))
    base_sharpe = float(baseline.get("drl_oos_portfolio", {}).get("sharpe_annual", 0.0))

    no_regression = (cand_ic >= base_ic - 0.002) and (cand_sharpe >= base_sharpe - 0.05)
    promote = bool(all_gates_ok and no_regression)

    verdict = {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "gates_passed": all_gates_ok,
        "no_regression": no_regression,
        "promote": promote,
        "candidate_ic": cand_ic,
        "baseline_ic": base_ic,
        "candidate_sharpe": cand_sharpe,
        "baseline_sharpe": base_sharpe,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    return verdict


if __name__ == "__main__":
    print(json.dumps(evaluate_shadow_promotion(), indent=2))
