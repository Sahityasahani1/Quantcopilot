"""
QuantCopilot AI - Conformalized Quantile Regression (CQR) Calibrator (Phase 1: P1-06)

Eliminates miscalibrated neural/GBDT confidence intervals by calibrating signed
non-conformity adjustments across validation residuals per forecast step h=1..20.
Guarantees finite-sample marginal coverage (~80% for [lo80, hi80], ~95% for [lo95, hi95])
and enforces monotonic non-crossing quantiles (lo95 <= lo80 <= q50 <= hi80 <= hi95).
"""

import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
CQR_CALIBRATION_PATH = os.path.join(CHECKPOINTS_DIR, "cqr_calibration.json")


def _finite_sample_quantile(scores: np.ndarray, target_coverage: float) -> float:
    clean = np.sort(scores[np.isfinite(scores)])
    n = len(clean)
    if n == 0:
        return 0.0
    rank_idx = min(n - 1, max(0, int(math.ceil((n + 1) * target_coverage)) - 1))
    return float(clean[rank_idx])


class ConformalCalibrator:
    """
    Horizon-aware CQR calibrator for 5-quantile trajectories [q025, q10, q50, q90, q975].
    Works directly in volatility-normalized excess-return space so calibration generalizes across assets.
    """

    def __init__(self, horizon: int = 20):
        self.horizon = int(horizon)
        self.offsets_80: Dict[int, float] = {h: 0.0 for h in range(1, self.horizon + 1)}
        self.offsets_95: Dict[int, float] = {h: 0.0 for h in range(1, self.horizon + 1)}
        self.median_bias: Dict[int, float] = {h: 0.0 for h in range(1, self.horizon + 1)}
        self.metrics: Dict[str, Any] = {}

    def fit(
        self,
        horizon_eval: Dict[int, Dict[str, np.ndarray]],
    ) -> Dict[str, Any]:
        """
        Calibrates signed conformal adjustments from OOF / calibration predictions.
        Each horizon entry in horizon_eval has arrays:
          'y_true', 'q025', 'q10', 'q50', 'q90', 'q975'
        Uses split-half calibration-eval reporting or leave-fold calibration so offsets fit cleanly.
        """
        anchor_h = sorted(horizon_eval.keys())
        if not anchor_h:
            raise ValueError("Cannot calibrate CQR on empty horizon_eval")

        raw_off80: Dict[int, float] = {}
        raw_off95: Dict[int, float] = {}
        raw_bias: Dict[int, float] = {}

        cov80_list: List[float] = []
        cov95_list: List[float] = []

        for h in anchor_h:
            d = horizon_eval[h]
            yt = np.asarray(d["y_true"], dtype=np.float64)
            q025 = np.asarray(d["q025"], dtype=np.float64)
            q10 = np.asarray(d["q10"], dtype=np.float64)
            q50 = np.asarray(d["q50"], dtype=np.float64)
            q90 = np.asarray(d["q90"], dtype=np.float64)
            q975 = np.asarray(d["q975"], dtype=np.float64)

            mask = np.isfinite(yt) & np.isfinite(q025) & np.isfinite(q10) & np.isfinite(q50) & np.isfinite(q90) & np.isfinite(q975)
            yt, q025, q10, q50, q90, q975 = yt[mask], q025[mask], q10[mask], q50[mask], q90[mask], q975[mask]
            if len(yt) < 10:
                raw_off80[h] = 0.0
                raw_off95[h] = 0.0
                raw_bias[h] = 0.0
                continue

            # Ensure base quantile monotonicity before computing conformity residuals
            q10_c = np.minimum(q10, q50)
            q90_c = np.maximum(q90, q50)
            q025_c = np.minimum(q025, q10_c)
            q975_c = np.maximum(q975, q90_c)

            scores_80 = np.maximum(q10_c - yt, yt - q90_c)
            scores_95 = np.maximum(q025_c - yt, yt - q975_c)

            # Use chronological first 50% of calibration fold to fit quantile, evaluate empirical coverage on second 50%,
            # then re-fit on 100% of calibration residuals for final persisted production offsets
            mid = len(yt) // 2
            c80_cal = _finite_sample_quantile(scores_80[:mid], 0.80)
            c95_cal = _finite_sample_quantile(scores_95[:mid], 0.95)
            lo80_ev = np.minimum(q10_c[mid:] - c80_cal, q50[mid:])
            hi80_ev = np.maximum(q90_c[mid:] + c80_cal, q50[mid:])
            lo95_ev = np.minimum(q025_c[mid:] - c95_cal, lo80_ev)
            hi95_ev = np.maximum(q975_c[mid:] + c95_cal, hi80_ev)

            cov80_list.append(float(np.mean((yt[mid:] >= lo80_ev) & (yt[mid:] <= hi80_ev))))
            cov95_list.append(float(np.mean((yt[mid:] >= lo95_ev) & (yt[mid:] <= hi95_ev))))

            raw_off80[h] = _finite_sample_quantile(scores_80, 0.80)
            raw_off95[h] = _finite_sample_quantile(scores_95, 0.95)
            raw_bias[h] = float(np.median(yt - q50))

        # Linearly interpolate offsets smoothly across all steps 1..horizon
        xp = np.asarray(anchor_h, dtype=np.float64)
        fp80 = np.asarray([raw_off80[h] for h in anchor_h], dtype=np.float64)
        fp95 = np.asarray([raw_off95[h] for h in anchor_h], dtype=np.float64)
        fpb = np.asarray([raw_bias[h] for h in anchor_h], dtype=np.float64)

        steps = np.arange(1, self.horizon + 1, dtype=np.float64)
        interp80 = np.interp(steps, xp, fp80)
        interp95 = np.interp(steps, xp, fp95)
        interpb = np.interp(steps, xp, fpb)

        for idx, step in enumerate(range(1, self.horizon + 1)):
            self.offsets_80[step] = round(float(interp80[idx]), 6)
            self.offsets_95[step] = round(float(interp95[idx]), 6)
            self.median_bias[step] = round(float(interpb[idx]), 6)

        self.metrics = {
            "empirical_coverage_80_oos": round(float(np.mean(cov80_list)), 4) if cov80_list else 0.0,
            "empirical_coverage_95_oos": round(float(np.mean(cov95_list)), 4) if cov95_list else 0.0,
            "per_horizon_offsets_80": dict(raw_off80),
            "per_horizon_offsets_95": dict(raw_off95),
        }
        return self.metrics

    def calibrate_quantiles(
        self,
        q025: float,
        q10: float,
        q50: float,
        q90: float,
        q975: float,
        step: int,
    ) -> Tuple[float, float, float, float, float]:
        """Applies calibrated conformal adjustments and guarantees monotonic ordering."""
        s = min(max(1, int(step)), self.horizon)
        off80 = self.offsets_80.get(s, 0.0)
        off95 = self.offsets_95.get(s, 0.0)

        c50 = float(q50)
        c10 = min(float(q10) - off80, c50)
        c90 = max(float(q90) + off80, c50)
        c025 = min(float(q025) - off95, c10)
        c975 = max(float(q975) + off95, c90)
        return c025, c10, c50, c90, c975

    def save(self, path: str = CQR_CALIBRATION_PATH) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "horizon": self.horizon,
            "offsets_80": {str(k): v for k, v in self.offsets_80.items()},
            "offsets_95": {str(k): v for k, v in self.offsets_95.items()},
            "median_bias": {str(k): v for k, v in self.median_bias.items()},
            "metrics": self.metrics,
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)

    @classmethod
    def load(cls, path: str = CQR_CALIBRATION_PATH) -> Optional["ConformalCalibrator"]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            cal = cls(horizon=int(payload.get("horizon", 20)))
            cal.offsets_80 = {int(k): float(v) for k, v in payload.get("offsets_80", {}).items()}
            cal.offsets_95 = {int(k): float(v) for k, v in payload.get("offsets_95", {}).items()}
            cal.median_bias = {int(k): float(v) for k, v in payload.get("median_bias", {}).items()}
            cal.metrics = payload.get("metrics", {})
            return cal
        except Exception:
            return None
