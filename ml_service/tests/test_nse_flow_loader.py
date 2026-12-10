"""Unit tests for ml_service.nse_flow_loader.

Covers the two things that can silently poison the model:

1. ``parse_fo_bhavcopy_df`` correctly derives market-wide PCR / OI / futures
   basis from both the UDiFF and legacy NSE F&O bhavcopy layouts (and degrades
   gracefully on empty / malformed input).
2. ``load_cached_flow_df`` applies a strict one-trading-day causal lag, so a
   bar dated T can never see flow data published after the T-1 close (zero
   lookahead leakage, no accidental forward fill).
"""

from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from ml_service import nse_flow_loader as flow  # noqa: E402
from ml_service.nse_flow_loader import (  # noqa: E402
    FO_SUMMARY_COLUMNS,
    load_cached_flow_df,
    parse_fo_bhavcopy_df,
)

TRADE_DATE = "2024-01-08"


def _udiff_bhavcopy() -> pd.DataFrame:
    """Minimal UDiFF-layout F&O bhavcopy (raw NSE column codes)."""
    rows = [
        # symbol, instr, optn_tp, strike, oi, vol, close, underlying
        ("NIFTY", "IDF", None, 0, 1000, 50, 21550.0, 21540.0),
        ("BANKNIFTY", "IDF", None, 0, 500, 20, 47800.0, 47760.0),
        ("NIFTY", "IDO", "CE", 21500, 400, 100, 120.0, 21540.0),
        ("NIFTY", "IDO", "CE", 21600, 200, 60, 80.0, 21540.0),
        ("NIFTY", "IDO", "PE", 21500, 300, 90, 90.0, 21540.0),
        ("NIFTY", "IDO", "PE", 21400, 300, 30, 60.0, 21540.0),
        ("BANKNIFTY", "IDO", "CE", 47800, 100, 10, 200.0, 47760.0),
        ("BANKNIFTY", "IDO", "PE", 47800, 100, 10, 210.0, 47760.0),
    ]
    return pd.DataFrame(
        [
            {
                "TRADDT": TRADE_DATE,
                "FININSTRMTP": instr,
                "TCKRSYMB": sym,
                "XPRYDT": "2024-01-25",
                "STRKPRIC": strike,
                "OPTNTP": opt,
                "OPNINTRST": oi,
                "TTLTRADGVOL": vol,
                "CLSPRIC": close,
                "UNDRLYGPRIC": und,
            }
            for sym, instr, opt, strike, oi, vol, close, und in rows
        ]
    )


def test_parse_udiff_bhavcopy_pcr_oi_and_volume():
    out = parse_fo_bhavcopy_df(_udiff_bhavcopy())

    assert list(out.columns) == FO_SUMMARY_COLUMNS
    assert len(out) == 1
    row = out.iloc[0]

    assert row["Date"] == TRADE_DATE
    # Calls: 400 + 200 + 100 = 700 ; Puts: 300 + 300 + 100 = 700.
    assert row["call_oi"] == pytest.approx(700.0)
    assert row["put_oi"] == pytest.approx(700.0)
    assert row["pcr_oi"] == pytest.approx(1.0)
    # Call vol: 100 + 60 + 10 = 170 ; Put vol: 90 + 30 + 10 = 130.
    assert row["pcr_vol"] == pytest.approx(130.0 / 170.0)

    # Total OI spans futures + options.
    assert row["total_oi"] == pytest.approx(1000 + 500 + 400 + 200 + 300 + 300 + 100 + 100)
    assert row["fut_oi"] == pytest.approx(1500.0)
    assert row["fut_count"] == 2
    # Equal-weighted basis: NIFTY 10/21540, BANKNIFTY 40/47760 (%).
    expected_basis = np.mean([10.0 / 21540.0 * 100.0, 40.0 / 47760.0 * 100.0])
    assert row["fut_basis_pct"] == pytest.approx(expected_basis)


def test_parse_legacy_bhavcopy_layout():
    raw = _udiff_bhavcopy().rename(
        columns={
            "TRADDT": "TIMESTAMP",
            "FININSTRMTP": "INSTRUMENT",
            "TCKRSYMB": "SYMBOL",
            "XPRYDT": "EXPIRY_DT",
            "STRKPRIC": "STRIKE_PR",
            "OPTNTP": "OPTION_TYP",
            "OPNINTRST": "OPEN_INT",
            "TTLTRADGVOL": "CONTRACTS",
            "CLSPRIC": "CLOSE",
            "UNDRLYGPRIC": "UNDERLYING",
        }
    )
    out = parse_fo_bhavcopy_df(raw)

    assert len(out) == 1
    assert out["pcr_oi"].iloc[0] == pytest.approx(1.0)
    assert out["fut_count"].iloc[0] == 2
    assert out["total_oi"].iloc[0] == pytest.approx(2900.0)


def test_parse_infers_option_type_from_symbol_suffix():
    """UDiFF dumps sometimes omit OPTNTP; CE/PE must come from the symbol."""
    raw = _udiff_bhavcopy().drop(columns=["OPTNTP"])
    opt_rows = raw["FININSTRMTP"] == "IDO"
    suffixes = ["CE", "CE", "PE", "PE", "CE", "PE"]
    raw.loc[opt_rows, "TCKRSYMB"] = [
        f"NIFTY24JAN{strike}{sfx}"
        for strike, sfx in zip(raw.loc[opt_rows, "STRKPRIC"].astype(int), suffixes)
    ]

    out = parse_fo_bhavcopy_df(raw)
    assert out["call_oi"].iloc[0] == pytest.approx(700.0)
    assert out["put_oi"].iloc[0] == pytest.approx(700.0)


@pytest.mark.parametrize("bad", [None, pd.DataFrame()])
def test_parse_empty_input_returns_schema(bad):
    out = parse_fo_bhavcopy_df(bad)
    assert out.empty
    assert list(out.columns) == FO_SUMMARY_COLUMNS


def test_parse_missing_required_columns_returns_schema():
    out = parse_fo_bhavcopy_df(pd.DataFrame({"foo": [1, 2], "bar": [3, 4]}))
    assert out.empty
    assert list(out.columns) == FO_SUMMARY_COLUMNS


# ---------------------------------------------------------------------------
# Causality: strict T-1 lag in load_cached_flow_df
# ---------------------------------------------------------------------------
def _write_caches(tmp_path: os.PathLike) -> tuple[pd.DataFrame, pd.DataFrame]:
    dates = pd.bdate_range("2024-01-01", periods=6)
    fii = pd.DataFrame(
        {
            "Date": dates,
            "fii_buy": np.arange(6) * 100.0 + 1.0,
            "fii_sell": np.arange(6) * 100.0,
            "fii_net": np.arange(6) * 100.0 + 1.0,
            "dii_buy": np.arange(6) * 50.0 + 2.0,
            "dii_sell": np.arange(6) * 50.0,
            "dii_net": np.arange(6) * 50.0 + 2.0,
        }
    )
    fo = pd.DataFrame(
        {
            "Date": dates,
            "pcr_oi": np.linspace(0.8, 1.3, 6),
            "pcr_vol": np.linspace(0.9, 1.4, 6),
            "total_oi": np.arange(6) * 1000.0 + 5000.0,
            "call_oi": np.arange(6) * 100.0 + 10.0,
            "put_oi": np.arange(6) * 100.0 + 20.0,
            "fut_oi": np.arange(6) * 10.0 + 1.0,
            "fut_count": np.arange(6) + 1,
            "fut_basis_pct": np.linspace(-0.1, 0.4, 6),
        }
    )
    fii_path = os.path.join(tmp_path, "FII_DII.csv")
    fo_path = os.path.join(tmp_path, "FO_SUMMARY.csv")
    fii.to_csv(fii_path, index=False)
    fo.to_csv(fo_path, index=False)
    return fii, fo


@pytest.fixture()
def patched_caches(tmp_path, monkeypatch):
    fii, fo = _write_caches(tmp_path)
    monkeypatch.setattr(flow, "FII_DII_PATH", os.path.join(tmp_path, "FII_DII.csv"))
    monkeypatch.setattr(flow, "FO_SUMMARY_PATH", os.path.join(tmp_path, "FO_SUMMARY.csv"))
    return fii, fo


def test_load_cached_flow_df_applies_strict_t_minus_one_lag(patched_caches):
    fii, fo = patched_caches
    out = load_cached_flow_df()  # apply_lag=True by default

    assert len(out) == len(fii)
    assert list(out["Date"]) == fii["Date"].dt.strftime("%Y-%m-%d").tolist()

    # First row has no prior trading day -> every feature must be NaN (no bfill).
    first = out.iloc[0]
    for col in out.columns:
        if col == "Date":
            continue
        assert pd.isna(first[col]), f"{col} leaked into the first row"

    # Row T must equal the raw value published on T-1, for every column.
    for i in range(1, len(out)):
        row = out.iloc[i]
        assert row["fii_net"] == pytest.approx(fii["fii_net"].iloc[i - 1])
        assert row["dii_net"] == pytest.approx(fii["dii_net"].iloc[i - 1])
        assert row["pcr_oi"] == pytest.approx(fo["pcr_oi"].iloc[i - 1])
        assert row["total_oi"] == pytest.approx(fo["total_oi"].iloc[i - 1])
        assert row["fut_basis_pct"] == pytest.approx(fo["fut_basis_pct"].iloc[i - 1])


def test_lag_is_pure_shift_no_forward_fill(patched_caches):
    """The lagged series must be an exact shift(1) of the raw series."""
    fii, _ = patched_caches
    out = load_cached_flow_df()

    lagged = out.set_index("Date")["fii_net"]
    raw = fii.set_index(fii["Date"].dt.strftime("%Y-%m-%d"))["fii_net"]
    expected = raw.shift(1)

    pd.testing.assert_series_equal(lagged, expected, check_names=False)


def test_load_without_lag_matches_raw_values(patched_caches):
    fii, fo = patched_caches
    out = load_cached_flow_df(apply_lag=False)

    assert len(out) == len(fii)
    assert out["fii_net"].tolist() == pytest.approx(fii["fii_net"].tolist())
    assert out["pcr_oi"].tolist() == pytest.approx(fo["pcr_oi"].tolist())


def test_changing_todays_flow_never_changes_todays_features(tmp_path, monkeypatch):
    """Zero-lookahead guarantee: mutating day-T cached flows leaves row T intact."""
    fii, fo = _write_caches(tmp_path)
    fii_path = os.path.join(tmp_path, "FII_DII.csv")
    fo_path = os.path.join(tmp_path, "FO_SUMMARY.csv")
    monkeypatch.setattr(flow, "FII_DII_PATH", fii_path)
    monkeypatch.setattr(flow, "FO_SUMMARY_PATH", fo_path)

    before = load_cached_flow_df()

    tampered = fii.copy()
    tampered.loc[3, "fii_net"] = 9_999.0  # same-day value for row index 3
    tampered.to_csv(fii_path, index=False)
    after = load_cached_flow_df()

    # Row 3 itself is unchanged (it only sees day 2) ...
    assert after.loc[3, "fii_net"] == pytest.approx(before.loc[3, "fii_net"])
    # ... while row 4 (the next trading day) correctly picks the new value up.
    assert after.loc[4, "fii_net"] == pytest.approx(9_999.0)


def test_missing_cache_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(flow, "FII_DII_PATH", os.path.join(tmp_path, "missing_fii.csv"))
    monkeypatch.setattr(flow, "FO_SUMMARY_PATH", os.path.join(tmp_path, "missing_fo.csv"))
    out = load_cached_flow_df()
    assert out.empty
    assert list(out.columns) == ["Date"]
