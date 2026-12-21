"""Unit tests for survivorship-free PIT universe builder and delisting returns."""

from __future__ import annotations

import pandas as pd

from ml_service.pit_universe_builder import (
    filter_pit_panel,
    inject_delisting_returns,
    parse_bhavcopy_file,
)


def test_parse_bhavcopy_and_delisting_return(tmp_path) -> None:
    bhav = tmp_path / "sec_bhavdata_full_01012020.csv"
    bhav.write_text(
        "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS\n"
        "DHFL, EQ, 01-Jan-2020, 18.0, 18.1, 18.5, 17.8, 18.2, 18.2, 18.1, 100000, 18.1\n"
        "BOND99, GS, 01-Jan-2020, 100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 10, 0.1\n",
        encoding="utf-8",
    )
    parsed = parse_bhavcopy_file(str(bhav))
    assert list(parsed["Symbol"]) == ["DHFL"]
    assert parsed["Date"].iloc[0] == "2020-01-01"

    delisted_df = inject_delisting_returns(parsed, exit_reason="DELISTED", delist_recovery_px=0.5)
    assert len(delisted_df) == 2
    assert delisted_df["Close"].iloc[-1] == 0.5
    assert bool(delisted_df["TerminalDelisting"].iloc[-1]) is True


def test_filter_pit_panel_prevents_lookahead_and_survivorship_bias() -> None:
    membership = {
        "DHFL": {"start_date": "2010-01-01", "end_date": "2021-06-15", "exit_reason": "DELISTED"},
        "NEWIPO": {"start_date": "2023-05-01", "end_date": "2026-12-15", "exit_reason": "ACTIVE"},
        "ILLIQ": {"start_date": "2015-01-01", "end_date": "2026-12-15", "exit_reason": "ACTIVE"},
    }
    snap = pd.DataFrame([
        {"Symbol": "DHFL", "ADV_INR": 8e7},
        {"Symbol": "NEWIPO", "ADV_INR": 9e7},
        {"Symbol": "ILLIQ", "ADV_INR": 1e6},
    ])
    res_2020 = filter_pit_panel(snap, membership, as_of_date="2020-03-01", min_adv_inr=5e7)
    assert list(res_2020["Symbol"]) == ["DHFL"]

    res_2024 = filter_pit_panel(snap, membership, as_of_date="2024-03-01", min_adv_inr=5e7)
    assert list(res_2024["Symbol"]) == ["NEWIPO"]
