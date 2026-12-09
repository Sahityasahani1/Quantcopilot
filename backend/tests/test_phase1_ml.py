"""
Phase 1 Verification Suite: Stationary PIT Alphas, Targets, Purged CV, CQR, FinBERT, Ensemble & DRL.
"""

from datetime import datetime, timezone
import os
import sys
import numpy as np
import pandas as pd
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.schemas import DeepForecastResponseSchema, DRLAgentSignalResponseSchema, DRLBacktestResponseSchema
from ml_service.conformal import ConformalCalibrator
from ml_service.deep_forecaster import DeepForecasterEngine
from ml_service.drl_policy import DRLExecutionSimulator
from ml_service.feature_engine import ALPHA_FEATURE_NAMES_V2, build_alpha_feature_matrix_v2
from ml_service.finbert_sentiment import finbert_engine
from ml_service.targets import compute_excess_return_targets, compute_triple_barrier_labels
from ml_service.validation import PurgedWalkForwardSplitter, deflated_sharpe_ratio, spearman_rank_ic


def _make_panel_df(n: int = 240, seed: int = 11) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2024-01-01", periods=n, freq="B").strftime("%Y-%m-%d")
    closes = 1200.0 * np.cumprod(1.0 + rng.normal(0.0004, 0.015, size=n))
    opens = closes * (1.0 + rng.normal(0.0, 0.003, size=n))
    highs = np.maximum(opens, closes) * (1.0 + np.abs(rng.normal(0.0, 0.006, size=n)))
    lows = np.minimum(opens, closes) * (1.0 - np.abs(rng.normal(0.0, 0.006, size=n)))
    vols = rng.integers(100_000, 1_500_000, size=n)
    trades = rng.integers(2_000, 40_000, size=n)
    deliv_pct = rng.uniform(25.0, 75.0, size=n)
    return pd.DataFrame({
        "Date": dates,
        "Open": opens,
        "High": highs,
        "Low": lows,
        "Close": closes,
        "AvgPrice": (highs + lows + closes) / 3.0,
        "Volume": vols,
        "Trades": trades,
        "DelivPct": deliv_pct,
    })


def test_v2_alpha_feature_count_finite_and_pit_causal():
    assert len(ALPHA_FEATURE_NAMES_V2) >= 45
    df = _make_panel_df(220, seed=17)
    mkt = _make_panel_df(220, seed=99)[["Date", "Close"]].copy()
    mac = pd.DataFrame({
        "Date": df["Date"],
        "VIX": np.linspace(12.0, 22.0, len(df)),
        "USDINR": np.linspace(82.0, 86.0, len(df)),
        "CRUDE": np.linspace(70.0, 85.0, len(df)),
        "SP500": np.linspace(4800.0, 5600.0, len(df)),
    })

    cutoff = 150
    df_pert = df.copy()
    df_pert.loc[cutoff + 1 :, ["Close", "High", "Low", "Open"]] *= 4.0
    df_pert.loc[cutoff + 1 :, "Volume"] *= 30
    df_pert.loc[cutoff + 1 :, "DelivPct"] = 98.0

    mkt_pert = mkt.copy()
    mkt_pert.loc[cutoff + 1 :, "Close"] *= 2.5

    mac_pert = mac.copy()
    mac_pert.loc[cutoff + 1 :, ["VIX", "USDINR", "CRUDE", "SP500"]] *= 3.0

    m1, names1 = build_alpha_feature_matrix_v2(df, market_df=mkt, macro_df=mac)
    m2, names2 = build_alpha_feature_matrix_v2(df_pert, market_df=mkt_pert, macro_df=mac_pert)

    assert names1 == names2 == ALPHA_FEATURE_NAMES_V2
    assert m1.shape == (len(df), len(ALPHA_FEATURE_NAMES_V2))
    assert np.isfinite(m1).all()
    assert np.isfinite(m2).all()
    # Changing bars > cutoff MUST leave rows 0..cutoff strictly unchanged!
    np.testing.assert_allclose(m1[: cutoff + 1], m2[: cutoff + 1], rtol=0.0, atol=1e-6)


def test_targets_and_triple_barrier_nan_tail_masking():
    df = _make_panel_df(160, seed=21)
    mkt = _make_panel_df(160, seed=5)[["Date", "Close"]].copy()
    tdf = compute_excess_return_targets(df, market_df=mkt, horizons=(1, 5, 20))
    assert np.isnan(tdf["target_ret_h20"].iloc[-20:]).all()
    assert np.isnan(tdf["target_ret_h5"].iloc[-5:]).all()
    assert np.isfinite(tdf["target_ret_h20"].iloc[:-20]).all()

    tb = compute_triple_barrier_labels(df, horizon=20, market_df=mkt)
    assert set(np.unique(tb["tb_label"].values)).issubset({-1, 0, 1, 2})
    assert (tb["tb_label"].iloc[-20:] == -1).all()


def test_purged_walk_forward_splitter_strict_purge_gap():
    dates = pd.date_range("2020-01-01", periods=900, freq="B").strftime("%Y-%m-%d").tolist()
    panel_dates = np.repeat(dates, 3)  # 3 symbols per date
    splitter = PurgedWalkForwardSplitter(n_splits=5, max_horizon=20, embargo_days=5, min_train_days=300)
    unique_d = np.sort(np.unique(pd.to_datetime(panel_dates)))

    folds = list(splitter.split(panel_dates))
    assert len(folds) >= 3
    for tr_idx, val_idx in folds:
        tr_max = pd.to_datetime(panel_dates[tr_idx]).max()
        val_min = pd.to_datetime(panel_dates[val_idx]).min()
        tr_pos = int(np.searchsorted(unique_d, tr_max))
        val_pos = int(np.searchsorted(unique_d, val_min))
        assert (val_pos - tr_pos) >= 25, f"Insufficient purge gap: {val_pos - tr_pos}"


def test_conformal_calibrator_monotonic_and_coverage():
    rng = np.random.default_rng(123)
    n = 1200
    y = rng.normal(0.0, 1.0, size=n)
    q50 = rng.normal(0.0, 0.25, size=n)
    # Intentionally miscalibrated too-narrow bands before CQR
    q10 = q50 - 0.5
    q90 = q50 + 0.5
    q025 = q50 - 0.9
    q975 = q50 + 0.9

    cqr = ConformalCalibrator(horizon=20)
    metrics = cqr.fit({
        5: {"y_true": y, "q025": q025, "q10": q10, "q50": q50, "q90": q90, "q975": q975},
        20: {"y_true": y, "q025": q025, "q10": q10, "q50": q50, "q90": q90, "q975": q975},
    })
    assert 0.74 <= metrics["empirical_coverage_80_oos"] <= 0.86
    assert 0.91 <= metrics["empirical_coverage_95_oos"] <= 0.99

    c025, c10, c50, c90, c975 = cqr.calibrate_quantiles(-0.8, -0.4, 0.1, 0.4, 0.8, step=5)
    assert c025 <= c10 <= c50 <= c90 <= c975


def test_finbert_synthetic_tag_and_causal_decay():
    fb = finbert_engine._generate_fallback_news("RELIANCE")
    assert all(item.get("is_synthetic") is True for item in fb)

    as_of = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
    past_art = {"published_at": "2025-06-01T10:00:00Z", "sentiment_score": 0.6, "confidence_pct": 85.0, "sentiment": "POSITIVE"}
    future_art = {"published_at": "2025-06-02T10:00:00Z", "sentiment_score": -0.9, "confidence_pct": 95.0, "sentiment": "NEGATIVE"}

    agg_past_only = finbert_engine.compute_aggregate_sentiment([past_art, future_art], as_of_ts=as_of)
    assert agg_past_only["overall_score"] > 0.5, "Future article leaked past as_of_ts boundary!"

    batch = finbert_engine.analyze_batch([
        "Reliance quarterly profit jumps 25% beating consensus estimates",
        "Severe regulatory penalty after accounting fraud discovery and margin crash",
    ])
    assert len(batch) == 2
    assert batch[0]["sentiment"] == "POSITIVE" and batch[0]["sentiment_score"] > 0.2
    assert batch[1]["sentiment"] == "NEGATIVE" and batch[1]["sentiment_score"] < -0.2


def test_deep_forecaster_and_drl_schema_compliance():
    df = _make_panel_df(260, seed=44)
    eng = DeepForecasterEngine(horizon=20)
    fc = eng.forecast("RELIANCE", df["Close"].tolist(), df=df, target_return_pct=6.0, timeframe_secs=86400)
    parsed_fc = DeepForecastResponseSchema(**fc)
    assert len(parsed_fc.trajectory) == 20
    for pt in parsed_fc.trajectory:
        assert pt.lowerConfidence95 <= pt.lowerConfidence80 <= pt.basePrice <= pt.upperConfidence80 <= pt.upperConfidence95

    # The live endpoint does not pass a discretionary target; every point must
    # still carry a numeric goal path (regression: goalPathPrice=None -> HTTP 503).
    fc_default = eng.forecast("RELIANCE", df["Close"].tolist(), df=df, timeframe_secs=86400)
    parsed_default = DeepForecastResponseSchema(**fc_default)
    assert all(pt.goalPathPrice == pt.basePrice for pt in parsed_default.trajectory)

    sim = DRLExecutionSimulator()
    sig = sim.evaluate_live_signal("RELIANCE", df["Close"].tolist(), df=df)
    Deep_DRL = DRLAgentSignalResponseSchema(**sig)
    assert Deep_DRL.recommendedAction in {"BUY_LONG", "SELL_SHORT", "HOLD_WAIT", "HEDGE_REDUCE"}

    bt = sim.simulate_backtest("RELIANCE", df["Close"].tolist(), df=df, initial_capital=100000.0)
    parsed_bt = DRLBacktestResponseSchema(**bt)
    assert len(parsed_bt.equityCurve) > 20

    # Quick check of validation stats functions
    ic = spearman_rank_ic(np.linspace(-1, 1, 50), np.linspace(-1, 1, 50) + 0.1)
    assert ic["overall_ic"] > 0.9
    dsr = deflated_sharpe_ratio(np.random.default_rng(1).normal(0.002, 0.01, size=252), n_trials=10)
    assert dsr["sharpe_annual"] > 1.0
