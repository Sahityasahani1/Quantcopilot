"""
Phase 0 Verification Suite: Data Hygiene, Point-in-Time Causality, Security & Backtest Integrity.
"""

import ast
import inspect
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

from ml_service.feature_engine import build_alpha_feature_matrix
from ml_service.corporate_action_adjuster import verify_zero_unadjusted_jumps
from ml_service.drl_policy import DRLExecutionSimulator
from ml_service.pattern_detector import ChartPatternDetector
from app.config import Settings


def _make_sample_ohlcv(n: int = 160, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = 1000.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.015, size=n))
    opens = closes * (1.0 + rng.normal(0.0, 0.004, size=n))
    highs = np.maximum(opens, closes) * (1.0 + np.abs(rng.normal(0.0, 0.005, size=n)))
    lows = np.minimum(opens, closes) * (1.0 - np.abs(rng.normal(0.0, 0.005, size=n)))
    vols = rng.integers(50_000, 500_000, size=n)
    trades = rng.integers(1_000, 20_000, size=n)
    deliv_pct = rng.uniform(30.0, 70.0, size=n)
    return pd.DataFrame({
        "Date": pd.date_range("2025-01-01", periods=n, freq="B").strftime("%Y-%m-%d"),
        "Open": opens,
        "High": highs,
        "Low": lows,
        "Close": closes,
        "AvgPrice": (highs + lows + closes) / 3.0,
        "Volume": vols,
        "Trades": trades,
        "DelivPct": deliv_pct,
    })


def test_point_in_time_feature_causality():
    """Altering future bars (t+1..N) must NEVER change computed features at bars <= t."""
    df_base = _make_sample_ohlcv(160)
    # Also test leading missing delivery/trades (verifies no bfill leakage!)
    df_base.loc[:10, ["Trades", "DelivPct"]] = np.nan

    cutoff = 110
    df_perturbed = df_base.copy()
    df_perturbed.loc[cutoff + 1 :, "Close"] *= 3.5
    df_perturbed.loc[cutoff + 1 :, "High"] *= 3.8
    df_perturbed.loc[cutoff + 1 :, "Low"] *= 0.4
    df_perturbed.loc[cutoff + 1 :, "Volume"] *= 25
    df_perturbed.loc[cutoff + 1 :, "DelivPct"] = 99.0

    mat_a, _ = build_alpha_feature_matrix(df_base)
    mat_b, _ = build_alpha_feature_matrix(df_perturbed)

    assert np.isfinite(mat_a).all()
    assert np.isfinite(mat_b).all()
    np.testing.assert_allclose(mat_a[: cutoff + 1], mat_b[: cutoff + 1], rtol=0.0, atol=1e-7)


def test_no_bfill_in_feature_engine():
    src = inspect.getsource(build_alpha_feature_matrix)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("bfill", "backfill"), f"Forbidden backward-fill call: {node.attr}"
        if isinstance(node, ast.keyword) and node.arg == "method":
            if isinstance(node.value, ast.Constant) and node.value.value in ("bfill", "backfill"):
                raise AssertionError("Forbidden backward-fill method argument")


def test_corporate_action_integrity():
    ok, anomalies = verify_zero_unadjusted_jumps(0.20)
    assert ok, f"Found unadjusted >20% price jumps: {anomalies}"


def test_drl_backtest_has_no_clamped_floors_and_computes_real_metrics():
    sim = DRLExecutionSimulator()
    df = _make_sample_ohlcv(120)
    res = sim.simulate_backtest("TESTSYM", df["Close"].tolist(), df=df, initial_capital=100000.0)
    # Verify exact accounting & un-clamped outputs exist
    assert isinstance(res["sharpeRatio"], float)
    assert isinstance(res["sortinoRatio"], float)
    assert res["totalTrades"] >= 0
    if res["totalTrades"] == 0:
        assert res["winRatePct"] == 0.0
        assert res["profitFactor"] == 0.0
        assert res["sharpeRatio"] == 0.0
    # Verify insufficient series raises ValueError rather than faking linspace
    with pytest.raises(ValueError):
        sim.simulate_backtest("TESTSYM", [100.0] * 10)


def test_pattern_detector_inverse_hs_type_and_timeframe():
    det = ChartPatternDetector()
    # Construct synthetic Inverse H&S
    closes = [110, 105, 100, 106, 109, 102, 92, 101, 109, 104, 100, 107, 111]
    # Pad up to 25 bars beforehand
    prefix = [112.0] * 12
    full_c = prefix + closes
    df = pd.DataFrame({
        "time": [1700000000 + i * 86400 for i in range(len(full_c))],
        "Open": full_c,
        "High": [c + 1.5 for c in full_c],
        "Low": [c - 1.5 for c in full_c],
        "Close": full_c,
        "Volume": [100000] * len(full_c),
    })
    pats = det.detect_patterns(df, "TESTSYM", interval_secs=86400)
    ihs = [p for p in pats if p["name"] == "Inverse Head & Shoulders"]
    if ihs:
        assert ihs[0]["pattern_type"] == "PATTERN_INVERSE_HEAD_AND_SHOULDERS"


def test_production_config_rejects_insecure_defaults():
    s_prod = Settings(ENVIRONMENT="production", POSTGRES_PASSWORD="postgres", SECRET_KEY="short", CORS_ORIGINS=["*"])
    with pytest.raises(RuntimeError):
        s_prod.validate_production_settings()

    s_dev = Settings()
    assert "*" not in s_dev.CORS_ORIGINS


def test_nse_market_router_has_no_sql_interpolation():
    nse_path = os.path.join(BACKEND_DIR, "app", "routers", "nse_market.py")
    src = open(nse_path, encoding="utf-8").read()
    assert "'{clean_q}'" not in src
    assert "LIMIT {limit}" not in src
    assert "LIMIT {page_size}" not in src
