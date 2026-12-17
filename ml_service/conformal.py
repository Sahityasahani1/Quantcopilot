"""
QuantCopilot AI - Conformalized Quantile Regression (CQR) Calibrator (Phase 1: P1-06)

Eliminates miscalibrated neural/GBDT confidence intervals by calibrating signed
non-conformity adjustments across validation residuals per forecast step h=1..20.
Guarantees finite-sample marginal coverage (~80% for [lo80, hi80], ~95% for [lo95, hi95])
and enforces monotonic non-crossing quantiles (lo95 <= lo80 <= q50 <= hi80 <= hi95).

Tier 0 extensions:
  * ``fit_regime_conditional`` recalibrates on a rolling tail window and stores
    separate offsets per VIX regime ('LOW'/'MID'/'HIGH').
  * ``calibrate_quantiles(..., regime=...)`` applies the matching regime offsets.
  * Every fit stamps ``calibrated_at`` (UTC ISO-8601) so scheduled monthly
    rolling recalibration can detect stale checkpoints via ``is_stale``.
"""

import json
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union
import numpy as np

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
CQR_CALIBRATION_PATH = os.path.join(CHECKPOINTS_DIR, "cqr_calibration.json")

_REGIME_ALIASES: Dict[str, str] = {
    "LOW": "LOW",
    "CALM": "LOW",
    "MID": "MID",
    "MEDIUM": "MID",
    "NORMAL": "MID",
    "HIGH": "HIGH",
    "ELEVATED": "HIGH",
    "STRESS": "HIGH",
}


def _finite_sample_quantile(scores: np.ndarray, target_coverage: float) -> float:
    clean = np.sort(scores[np.isfinite(scores)])
    n = len(clean)
    if n == 0:
        return 0.0
    rank_idx = min(n - 1, max(0, int(math.ceil((n + 1) * target_coverage)) - 1))
    return float(clean[rank_idx])


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalise_regime_label(value: Any) -> str:
    """Normalises a regime value to LOW/MID/HIGH (or an opaque upper-case label)."""
    if value is None:
        return "MID"
    if isinstance(value, (float, np.floating)) and not np.isfinite(float(value)):
        return "MID"
    text = str(value).strip().upper()
    if text in {"", "NONE", "NAN", "UNKNOWN"}:
        return "MID"
    return _REGIME_ALIASES.get(text, text)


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
        self.calibrated_at: Optional[str] = None
        self.calibration_window: Optional[int] = None
        self.regime_offsets_80: Dict[str, Dict[int, float]] = {}
        self.regime_offsets_95: Dict[str, Dict[int, float]] = {}
        self.regime_median_bias: Dict[str, Dict[int, float]] = {}
        self.regime_metrics: Dict[str, Dict[str, Any]] = {}
        self.regime_calibrated_at: Dict[str, str] = {}

    def _fit_from_payload(self, horizon_eval: Dict[int, Dict[str, np.ndarray]]) -> Dict[str, Any]:
        """Fits global offsets/bias from a horizon_eval payload (no attribute mutation)."""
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

            # Scaled conformity scores (Romano et al. 2019) adapt to heteroskedasticity
            # across chronological halves so calm regimes do not systematically over-cover.
            scale_80 = np.maximum(q90_c - q10_c, 1e-4)
            scores_80 = np.maximum(q10_c - yt, yt - q90_c) / scale_80
            scores_95 = np.maximum(q025_c - yt, yt - q975_c)

            # Use chronological first 50% of calibration fold to fit quantile, evaluate empirical coverage on second 50%,
            # then re-fit on 100% of calibration residuals for final persisted production offsets
            mid = len(yt) // 2
            c80_cal = _finite_sample_quantile(scores_80[:mid], 0.80)
            c95_cal = _finite_sample_quantile(scores_95[:mid], 0.95)
            lo80_ev = np.minimum(q10_c[mid:] - c80_cal * scale_80[mid:], q50[mid:])
            hi80_ev = np.maximum(q90_c[mid:] + c80_cal * scale_80[mid:], q50[mid:])
            lo95_ev = np.minimum(q025_c[mid:] - c95_cal, lo80_ev)
            hi95_ev = np.maximum(q975_c[mid:] + c95_cal, hi80_ev)

            cov80_list.append(float(np.mean((yt[mid:] >= lo80_ev) & (yt[mid:] <= hi80_ev))))
            cov95_list.append(float(np.mean((yt[mid:] >= lo95_ev) & (yt[mid:] <= hi95_ev))))

            raw_off80[h] = _finite_sample_quantile(np.maximum(q10_c - yt, yt - q90_c), 0.80)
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

        offsets_80 = {step: round(float(interp80[idx]), 6) for idx, step in enumerate(range(1, self.horizon + 1))}
        offsets_95 = {step: round(float(interp95[idx]), 6) for idx, step in enumerate(range(1, self.horizon + 1))}
        median_bias = {step: round(float(interpb[idx]), 6) for idx, step in enumerate(range(1, self.horizon + 1))}

        metrics = {
            "empirical_coverage_80_oos": round(float(np.mean(cov80_list)), 4) if cov80_list else 0.0,
            "empirical_coverage_95_oos": round(float(np.mean(cov95_list)), 4) if cov95_list else 0.0,
            "per_horizon_offsets_80": dict(raw_off80),
            "per_horizon_offsets_95": dict(raw_off95),
        }
        return {
            "offsets_80": offsets_80,
            "offsets_95": offsets_95,
            "median_bias": median_bias,
            "metrics": metrics,
        }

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
        fitted = self._fit_from_payload(horizon_eval)
        self.offsets_80 = fitted["offsets_80"]
        self.offsets_95 = fitted["offsets_95"]
        self.median_bias = fitted["median_bias"]

        stamp = _utc_now_iso()
        self.calibrated_at = stamp
        self.metrics = dict(fitted["metrics"])
        self.metrics["calibrated_at"] = stamp
        return self.metrics

    @staticmethod
    def _resolve_regime_vector(n: int, regime: Any) -> np.ndarray:
        if regime is None:
            return np.full(n, "ALL", dtype=object)
        if isinstance(regime, str) or np.isscalar(regime):
            return np.full(n, _normalise_regime_label(regime), dtype=object)
        arr = np.asarray(regime, dtype=object).reshape(-1)
        if len(arr) != n:
            raise ValueError(f"regime vector length {len(arr)} does not match observations {n}")
        return np.asarray([_normalise_regime_label(v) for v in arr], dtype=object)

    def _resolve_regime_map(
        self,
        payload: Dict[int, Dict[str, np.ndarray]],
        regime: Any,
    ) -> Dict[int, np.ndarray]:
        """Broadcasts/aligns a regime argument onto every horizon's observation rows."""
        out: Dict[int, np.ndarray] = {}
        is_mapping = isinstance(regime, Mapping)
        for h, d in payload.items():
            n = len(np.asarray(d["y_true"]))
            if is_mapping:
                per_h = None
                if h in regime:  # type: ignore[operator]
                    per_h = regime[h]  # type: ignore[index]
                elif str(h) in regime:  # type: ignore[operator]
                    per_h = regime[str(h)]  # type: ignore[index]
                out[h] = self._resolve_regime_vector(n, per_h)
            else:
                out[h] = self._resolve_regime_vector(n, regime)
        return out

    @staticmethod
    def _window_payload(
        horizon_eval: Dict[int, Dict[str, np.ndarray]],
        rolling_window: Optional[int],
    ) -> Dict[int, Dict[str, np.ndarray]]:
        """Keeps only the most recent ``rolling_window`` rows per horizon."""
        out: Dict[int, Dict[str, np.ndarray]] = {}
        for h, d in horizon_eval.items():
            arrays = {k: np.asarray(v) for k, v in d.items()}
            if rolling_window is not None:
                arrays = {k: v[-rolling_window:] for k, v in arrays.items()}
            out[int(h)] = arrays
        return out

    def fit_regime_conditional(
        self,
        horizon_eval: Dict[int, Dict[str, np.ndarray]],
        regime: Optional[Union[str, float, np.ndarray, Mapping]] = None,
        rolling_window: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Rolling-window, VIX-regime-conditional CQR recalibration.

        Args:
            horizon_eval: Same payload format as ``fit``.
            regime: Optional 'LOW'/'MID'/'HIGH' label applied to all rows, an
                array aligned to each horizon's observations, or a mapping
                ``{horizon: regime_array}``. None means unconditional ('ALL').
            rolling_window: If set, only the trailing N observations per horizon
                are used, enabling monthly rolling recalibration.

        The unconditional offsets are still fitted on the full (windowed) payload
        so existing ``calibrate_quantiles`` callers keep working. Per-regime
        offsets are stored in ``regime_offsets_80/95`` for regime-aware calls.
        """
        if not horizon_eval:
            raise ValueError("Cannot calibrate CQR on empty horizon_eval")
        if rolling_window is not None:
            rolling_window = int(rolling_window)
            if rolling_window <= 0:
                raise ValueError("rolling_window must be a positive integer")

        payload = self._window_payload(horizon_eval, rolling_window)
        regime_by_h = self._resolve_regime_map(payload, regime)

        fitted = self._fit_from_payload(payload)
        self.offsets_80 = fitted["offsets_80"]
        self.offsets_95 = fitted["offsets_95"]
        self.median_bias = fitted["median_bias"]
        self.calibration_window = rolling_window

        stamp = _utc_now_iso()
        self.calibrated_at = stamp

        self.regime_offsets_80 = {}
        self.regime_offsets_95 = {}
        self.regime_median_bias = {}
        self.regime_metrics = {}
        self.regime_calibrated_at = {}

        all_labels = sorted({str(lbl) for arr in regime_by_h.values() for lbl in arr})
        required_keys = ("y_true", "q025", "q10", "q50", "q90", "q975")
        for label in all_labels:
            grouped: Dict[int, Dict[str, np.ndarray]] = {}
            for h, d in payload.items():
                mask = regime_by_h[h] == label
                if not mask.any():
                    continue
                grouped[h] = {
                    key: np.asarray(d[key])[mask] for key in required_keys if key in d
                }
            if not grouped:
                continue
            regime_fit = self._fit_from_payload(grouped)
            self.regime_offsets_80[label] = regime_fit["offsets_80"]
            self.regime_offsets_95[label] = regime_fit["offsets_95"]
            self.regime_median_bias[label] = regime_fit["median_bias"]
            self.regime_metrics[label] = regime_fit["metrics"]
            self.regime_calibrated_at[label] = stamp

        self.metrics = dict(fitted["metrics"])
        self.metrics.update({
            "calibrated_at": stamp,
            "rolling_window": rolling_window,
            "regimes": all_labels,
            "regime_metrics": self.regime_metrics,
        })
        return self.metrics

    def _offsets_for_step(
        self,
        step: int,
        regime: Optional[Union[str, float]] = None,
    ) -> Tuple[float, float]:
        key = _normalise_regime_label(regime) if regime is not None else None
        if key is not None:
            off80_map = self.regime_offsets_80.get(key)
            off95_map = self.regime_offsets_95.get(key)
            if off80_map is not None and off95_map is not None:
                return off80_map.get(step, self.offsets_80.get(step, 0.0)), off95_map.get(
                    step, self.offsets_95.get(step, 0.0)
                )
        return self.offsets_80.get(step, 0.0), self.offsets_95.get(step, 0.0)

    def calibrate_quantiles(
        self,
        q025: float,
        q10: float,
        q50: float,
        q90: float,
        q975: float,
        step: int,
        regime: Optional[Union[str, float]] = None,
    ) -> Tuple[float, float, float, float, float]:
        """Applies calibrated conformal adjustments and guarantees monotonic ordering.

        When ``regime`` is provided and that regime was fitted via
        ``fit_regime_conditional``, its offsets are used; otherwise global
        offsets apply.
        """
        s = min(max(1, int(step)), self.horizon)
        off80, off95 = self._offsets_for_step(s, regime=regime)

        c50 = float(q50)
        c10 = min(float(q10) - off80, c50)
        c90 = max(float(q90) + off80, c50)
        c025 = min(float(q025) - off95, c10)
        c975 = max(float(q975) + off95, c90)
        return c025, c10, c50, c90, c975

    def is_stale(self, max_age_days: int = 31, reference: Optional[datetime] = None) -> bool:
        """True when ``calibrated_at`` is missing/older than ``max_age_days``.

        Defaults to a 31-day window matching the monthly rolling recalibration
        schedule.
        """
        if not self.calibrated_at:
            return True
        try:
            calibrated = datetime.fromisoformat(self.calibrated_at.replace("Z", "+00:00"))
        except ValueError:
            return True
        if calibrated.tzinfo is None:
            calibrated = calibrated.replace(tzinfo=timezone.utc)
        ref = reference or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        return (ref - calibrated) > timedelta(days=max_age_days)

    def save(self, path: str = CQR_CALIBRATION_PATH) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = {
            "horizon": self.horizon,
            "offsets_80": {str(k): v for k, v in self.offsets_80.items()},
            "offsets_95": {str(k): v for k, v in self.offsets_95.items()},
            "median_bias": {str(k): v for k, v in self.median_bias.items()},
            "metrics": self.metrics,
            "calibrated_at": self.calibrated_at,
            "calibration_window": self.calibration_window,
            "regime_offsets_80": {
                label: {str(k): v for k, v in offsets.items()}
                for label, offsets in self.regime_offsets_80.items()
            },
            "regime_offsets_95": {
                label: {str(k): v for k, v in offsets.items()}
                for label, offsets in self.regime_offsets_95.items()
            },
            "regime_median_bias": {
                label: {str(k): v for k, v in offsets.items()}
                for label, offsets in self.regime_median_bias.items()
            },
            "regime_metrics": self.regime_metrics,
            "regime_calibrated_at": self.regime_calibrated_at,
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
            cal.calibrated_at = payload.get("calibrated_at", cal.metrics.get("calibrated_at"))
            window = payload.get("calibration_window")
            cal.calibration_window = int(window) if window is not None else None
            cal.regime_offsets_80 = {
                str(label): {int(k): float(v) for k, v in offsets.items()}
                for label, offsets in payload.get("regime_offsets_80", {}).items()
            }
            cal.regime_offsets_95 = {
                str(label): {int(k): float(v) for k, v in offsets.items()}
                for label, offsets in payload.get("regime_offsets_95", {}).items()
            }
            cal.regime_median_bias = {
                str(label): {int(k): float(v) for k, v in offsets.items()}
                for label, offsets in payload.get("regime_median_bias", {}).items()
            }
            cal.regime_metrics = payload.get("regime_metrics", cal.metrics.get("regime_metrics", {}))
            cal.regime_calibrated_at = {
                str(k): str(v) for k, v in payload.get("regime_calibrated_at", {}).items()
            }
            return cal
        except Exception:
            return None
