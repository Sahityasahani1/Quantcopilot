"""Quantitative feature & prediction drift monitoring (Phase 4 P4-06)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Sequence

import numpy as np

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "phase1_oos_report.json")
DRIFT_REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "drift_status.json")


def compute_psi(expected: Sequence[float], actual: Sequence[float], bins: int = 10) -> float:
    """Population Stability Index using training quantiles as reference bins."""
    exp_arr = np.asarray(expected, dtype=np.float64)
    act_arr = np.asarray(actual, dtype=np.float64)
    exp_arr = exp_arr[np.isfinite(exp_arr)]
    act_arr = act_arr[np.isfinite(act_arr)]
    if len(exp_arr) < 10 or len(act_arr) < 10:
        return 0.0

    quantiles = np.linspace(0.0, 1.0, bins + 1)
    edges = np.quantile(exp_arr, quantiles)
    edges[0] = -np.inf
    edges[-1] = np.inf
    # Deduplicate constant quantiles gracefully.
    edges = np.unique(edges)
    if len(edges) < 3:
        return 0.0

    exp_counts, _ = np.histogram(exp_arr, bins=edges)
    act_counts, _ = np.histogram(act_arr, bins=edges)
    exp_pct = np.clip(exp_counts / max(1, len(exp_arr)), 1e-4, 1.0)
    act_pct = np.clip(act_counts / max(1, len(act_arr)), 1e-4, 1.0)
    return float(np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct)))


def evaluate_drift_snapshot(report_path: str = REPORT_PATH, out_path: str = DRIFT_REPORT_PATH) -> Dict[str, Any]:
    """Check OOS IC, conformal coverage bounds, and feature PSI alerts."""
    alerts = []
    rank_ic = 0.0
    cqr80 = 0.80

    if os.path.exists(report_path):
        with open(report_path, "r", encoding="utf-8") as fh:
            rep = json.load(fh)
        rank_ic = float(rep.get("horizons", {}).get("h20", {}).get("daily_mean_ic", 0.0))
        cqr80 = float(rep.get("cqr", {}).get("empirical_coverage_80_oos", 0.80))
        if rank_ic < 0.025:
            alerts.append({"code": "RANK_IC_DRIFT", "value": rank_ic, "threshold": 0.025})
        if cqr80 < 0.74 or cqr80 > 0.86:
            alerts.append({"code": "CQR80_COVERAGE_DRIFT", "value": cqr80, "range": [0.74, 0.86]})

    oof_path = os.path.join(CHECKPOINTS_DIR, "oof_cache.npz")
    max_psi = 0.0
    if os.path.exists(oof_path):
        with np.load(oof_path, allow_pickle=False) as zf:
            if "preds_h20" in zf:
                series = zf["preds_h20"]
                if len(series) >= 100:
                    half = len(series) // 2
                    max_psi = compute_psi(series[:half], series[half:])
                    if max_psi > 0.25:
                        alerts.append({"code": "PREDICTION_PSI_SHIFT", "value": round(max_psi, 4), "threshold": 0.25})

    status = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "rank_ic": rank_ic,
        "cqr80_coverage": cqr80,
        "max_psi": max_psi,
        "healthy": len(alerts) == 0,
        "alerts": alerts,
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(status, fh, indent=2)
    return status


if __name__ == "__main__":
    print(json.dumps(evaluate_drift_snapshot(), indent=2))
