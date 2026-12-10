"""Tier 0 regression tests: label uniqueness, tuned triple barriers, rolling CQR.

Covers the three Tier 0 deliverables:
  1. ``compute_label_uniqueness_weights`` (Lopez de Prado average uniqueness)
  2. ``get_barrier_config`` per-horizon / VIX-regime presets plus
     ``compute_triple_barrier_labels`` regime wiring
  3. ``ConformalCalibrator.fit_regime_conditional`` /
     ``calibrate_quantiles(..., regime=...)`` and ``calibrated_at`` metadata

Run:

    python -m pytest ml_service/tests/test_tier0_labels_cqr.py -q
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from ml_service.conformal import ConformalCalibrator  # noqa: E402
from ml_service.targets import (  # noqa: E402
    compute_label_uniqueness_weights,
    compute_triple_barrier_labels,
    get_barrier_config,
    normalise_vix_regime,
)


# ---------------------------------------------------------------------------
# 1. Label uniqueness weights
# ---------------------------------------------------------------------------


def test_uniqueness_non_overlapping_labels_are_one():
    weights = compute_label_uniqueness_weights(["A"] * 3, [0, 2, 4], [1, 3, 5])
    assert weights.dtype == np.float32
    assert np.allclose(weights, 1.0)


def test_uniqueness_identical_spans_share_weight():
    # Four labels covering bars 0..3 -> each bar concurrency 4 -> u_i = 1/4.
    weights = compute_label_uniqueness_weights(["A"] * 4, [0, 0, 0, 0], [3, 3, 3, 3])
    assert np.allclose(weights, 0.25, atol=1e-6)


def test_uniqueness_partial_overlap_matches_manual_average():
    # Inclusive spans [0,2] and [1,3] give per-bar concurrency [1, 2, 2, 1].
    #   u0 = mean(1/1, 1/2, 1/2) = 2/3
    #   u1 = mean(1/2, 1/2, 1/1) = 2/3
    weights = compute_label_uniqueness_weights(["A", "A"], [0, 1], [2, 3])
    assert np.allclose(weights, [2 / 3, 2 / 3], atol=1e-6)


def test_uniqueness_is_scoped_per_asset():
    # Two assets with fully overlapping bar ranges must not inflate concurrency.
    weights = compute_label_uniqueness_weights(["A", "B"], [0, 0], [5, 5])
    assert np.allclose(weights, 1.0)


def test_uniqueness_weights_stay_in_unit_interval():
    rng = np.random.default_rng(7)
    n = 200
    starts = rng.integers(0, 150, size=n)
    ends = starts + rng.integers(1, 20, size=n)
    assets = rng.choice(["A", "B", "C"], size=n)
    weights = compute_label_uniqueness_weights(assets, starts, ends)
    assert weights.shape == (n,)
    assert np.all(weights > 0.0)
    assert np.all(weights <= 1.0 + 1e-6)


def test_uniqueness_empty_input_returns_empty_array():
    weights = compute_label_uniqueness_weights([], [], [])
    assert weights.size == 0


def test_uniqueness_rejects_malformed_spans():
    with pytest.raises(ValueError):
        compute_label_uniqueness_weights(["A"], [0, 1], [2])
    with pytest.raises(ValueError):
        compute_label_uniqueness_weights(["A"], [-1], [2])
    with pytest.raises(ValueError):
        compute_label_uniqueness_weights(["A"], [5], [2])


# ---------------------------------------------------------------------------
# 2. Barrier configuration
# ---------------------------------------------------------------------------


def test_barrier_config_h20_mid_reproduces_legacy_defaults():
    assert get_barrier_config(20, "MID") == (1.25, 1.0, 0.35)
    # Default regime is MID.
    assert get_barrier_config(20) == get_barrier_config(20, None)


@pytest.mark.parametrize("horizon", [1, 3, 5, 10, 20])
def test_barrier_config_anchor_presets_are_positive(horizon):
    pt, sl, db = get_barrier_config(horizon, "MID")
    assert pt > 0 and sl > 0 and db > 0


def test_barrier_config_high_regime_tightens_deadband():
    _, _, mid_db = get_barrier_config(10, "MID")
    _, _, high_db = get_barrier_config(10, "HIGH")
    low_pt, _, _ = get_barrier_config(10, "LOW")
    mid_pt, _, _ = get_barrier_config(10, "MID")
    assert high_db < mid_db
    assert low_pt > mid_pt


def test_barrier_config_accepts_case_insensitive_and_numeric_regimes():
    assert get_barrier_config(5, "high") == get_barrier_config(5, "HIGH")
    assert normalise_vix_regime(12.0) == "LOW"
    assert normalise_vix_regime(20.0) == "MID"
    assert normalise_vix_regime(35.0) == "HIGH"
    assert get_barrier_config(5, 35.0) == get_barrier_config(5, "HIGH")
    assert normalise_vix_regime("stress") == "HIGH"
    assert normalise_vix_regime("not-a-regime") == "MID"


def test_barrier_config_interpolates_between_anchors():
    pt3, sl3, db3 = get_barrier_config(3, "MID")
    pt5, sl5, db5 = get_barrier_config(5, "MID")
    pt4, sl4, db4 = get_barrier_config(4, "MID")
    for mid, lo, hi in ((pt4, pt3, pt5), (sl4, sl3, sl5), (db4, db3, db5)):
        assert lo < mid < hi


def test_barrier_config_rejects_non_positive_horizon():
    with pytest.raises(ValueError):
        get_barrier_config(0)
    with pytest.raises(ValueError):
        get_barrier_config(-5)


def _synthetic_ohlcv(n: int = 220, drift: float = 0.0015, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    steps = rng.normal(drift, 0.01, size=n)
    close = 100.0 * np.exp(np.cumsum(steps))
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.004, size=n)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.004, size=n)))
    dates = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({"Date": dates, "Open": close, "High": high, "Low": low, "Close": close, "Volume": 1_000_000})


def test_triple_barrier_labels_respect_warmup_and_tail():
    df = _synthetic_ohlcv()
    horizon, warmup = 5, 30
    out = compute_triple_barrier_labels(df, horizon=horizon, min_warmup=warmup)
    labels = out["tb_label"].to_numpy()
    assert len(labels) == len(df)
    assert np.all(labels[:warmup] == -1)
    assert np.all(labels[len(df) - horizon:] == -1)
    valid = labels[warmup : len(df) - horizon]
    assert set(np.unique(valid)).issubset({0, 1, 2})
    assert out["tb_touch_step"].between(1, horizon).all()


def test_triple_barrier_labels_respond_to_vix_regime_and_overrides():
    df = _synthetic_ohlcv()
    low = compute_triple_barrier_labels(df, horizon=10, vix_regime="LOW")
    high = compute_triple_barrier_labels(df, horizon=10, vix_regime="HIGH")
    # Different barrier presets must change at least some labels.
    assert not np.array_equal(low["tb_label"].to_numpy(), high["tb_label"].to_numpy())

    # Explicit multipliers still override the presets (legacy API preserved).
    override = compute_triple_barrier_labels(df, horizon=10, pt_mult=1.25, sl_mult=1.0, deadband_mult=0.35)
    assert set(np.unique(override["tb_label"].to_numpy()[30:-10])).issubset({0, 1, 2})


def test_triple_barrier_labels_trend_direction():
    df = _synthetic_ohlcv(drift=0.01, seed=3)
    out = compute_triple_barrier_labels(df, horizon=5)
    valid = out["tb_label"].to_numpy()[30:-5]
    bullish = float(np.mean(valid == 2))
    bearish = float(np.mean(valid == 0))
    assert bullish > bearish


# ---------------------------------------------------------------------------
# 3. Regime-conditional rolling CQR
# ---------------------------------------------------------------------------


def _payload(n: int, horizon: int = 5, noise=1.0, seed: int = 1):
    rng = np.random.default_rng(seed)
    scale = np.asarray(noise, dtype=np.float64)
    y = rng.normal(0.0, 1.0, size=n) * (scale if scale.ndim else np.full(n, float(scale)))
    q50 = np.zeros(n)
    q10 = np.full(n, -0.5)
    q90 = np.full(n, 0.5)
    q025 = np.full(n, -1.0)
    q975 = np.full(n, 1.0)
    return {
        horizon: {
            "y_true": y,
            "q025": q025,
            "q10": q10,
            "q50": q50,
            "q90": q90,
            "q975": q975,
        }
    }


def _regime_split(n: int):
    """First half LOW (wide errors), second half MID (calm)."""
    return np.array(["LOW"] * (n // 2) + ["MID"] * (n - n // 2), dtype=object)


def _regime_payload(n: int, seed: int = 2):
    """LOW rows have 6x the residual scale of MID rows."""
    scale = np.concatenate([np.full(n // 2, 3.0), np.full(n - n // 2, 0.5)])
    return _payload(n, noise=scale, seed=seed)


def test_fit_regime_conditional_sets_timestamp_and_regime_offsets():
    cal = ConformalCalibrator(horizon=5)
    payload = _regime_payload(200)
    metrics = cal.fit_regime_conditional(payload, regime=_regime_split(200))

    assert isinstance(cal.calibrated_at, str)
    parsed = datetime.fromisoformat(cal.calibrated_at.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert metrics["calibrated_at"] == cal.calibrated_at
    assert metrics["rolling_window"] is None
    assert set(metrics["regimes"]) == {"LOW", "MID"}
    assert cal.is_stale(max_age_days=1) is False

    for label in ("LOW", "MID"):
        assert set(cal.regime_offsets_80[label].keys()) == set(range(1, 6))
        assert set(cal.regime_offsets_95[label].keys()) == set(range(1, 6))
        assert cal.regime_calibrated_at[label] == cal.calibrated_at
    assert set(cal.regime_metrics) == {"LOW", "MID"}


def test_regime_conditional_offsets_differ_from_global():
    cal = ConformalCalibrator(horizon=5)
    cal.fit_regime_conditional(_regime_payload(400, seed=2), regime=_regime_split(400))
    # LOW rows carry 3x the residual magnitude, so their 80% offset must exceed global.
    assert cal.regime_offsets_80["LOW"][1] > cal.offsets_80[1]
    # MID rows are calm, so their offset must be below the LOW offset.
    assert cal.regime_offsets_80["MID"][1] < cal.regime_offsets_80["LOW"][1]


def test_calibrate_quantiles_regime_aware_and_monotonic():
    cal = ConformalCalibrator(horizon=5)
    cal.fit_regime_conditional(_regime_payload(300, seed=4), regime=_regime_split(300))

    base = (0.1, 0.5, 1.0, 1.5, 1.9)
    global_out = cal.calibrate_quantiles(*base, step=2)
    low_out = cal.calibrate_quantiles(*base, step=2, regime="LOW")
    unknown_out = cal.calibrate_quantiles(*base, step=2, regime="UNFITTED")

    for out in (global_out, low_out, unknown_out):
        c025, c10, c50, c90, c975 = out
        assert c025 <= c10 <= c50 <= c90 <= c975

    assert low_out[0] < global_out[0] and low_out[4] > global_out[4]
    # Unknown regimes fall back to global offsets.
    assert unknown_out == global_out


def test_calibrate_quantiles_accepts_batch_labels_and_float_vix():
    cal = ConformalCalibrator(horizon=5)
    cal.fit_regime_conditional(_payload(120, seed=5), regime="elevated")
    assert "HIGH" in cal.regime_offsets_80
    _, _ = None, None
    a = cal.calibrate_quantiles(1.0, 2.0, 3.0, 4.0, 5.0, step=1, regime=35.0)
    b = cal.calibrate_quantiles(1.0, 2.0, 3.0, 4.0, 5.0, step=1, regime="HIGH")
    assert a == b


def test_rolling_window_limits_calibration_sample():
    cal = ConformalCalibrator(horizon=3)
    cal.fit_regime_conditional(_payload(500, horizon=3, seed=6), regime="MID", rolling_window=50)
    assert cal.calibration_window == 50
    assert cal.metrics["rolling_window"] == 50
    with pytest.raises(ValueError):
        cal.fit_regime_conditional(_payload(10, horizon=3), rolling_window=0)


def test_fit_without_regime_still_isolates_all_regime():
    cal = ConformalCalibrator(horizon=2)
    cal.fit(_payload(80, horizon=2, seed=8))
    assert cal.calibrated_at is not None
    out = cal.calibrate_quantiles(-2.0, -1.0, 0.0, 1.0, 2.0, step=1, regime="LOW")
    ref = cal.calibrate_quantiles(-2.0, -1.0, 0.0, 1.0, 2.0, step=1)
    assert out == ref


def test_regime_conditional_save_load_roundtrip(tmp_path):
    path = str(tmp_path / "cqr_calibration.json")
    cal = ConformalCalibrator(horizon=4)
    cal.fit_regime_conditional(
        _regime_payload(160, seed=9), regime=_regime_split(160)[-120:], rolling_window=120
    )
    cal.save(path)

    restored = ConformalCalibrator.load(path)
    assert restored is not None
    assert restored.horizon == 4
    assert restored.calibrated_at == cal.calibrated_at
    assert restored.calibration_window == 120
    assert restored.regime_offsets_80 == cal.regime_offsets_80
    assert restored.regime_offsets_95 == cal.regime_offsets_95
    assert restored.regime_calibrated_at == cal.regime_calibrated_at
    assert restored.is_stale(max_age_days=1) is False


def test_is_stale_detects_old_or_missing_timestamps():
    cal = ConformalCalibrator(horizon=2)
    assert cal.is_stale() is True
    cal.calibrated_at = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    assert cal.is_stale(max_age_days=31) is True
    assert cal.is_stale(max_age_days=60) is False
    cal.calibrated_at = "not-a-timestamp"
    assert cal.is_stale() is True
