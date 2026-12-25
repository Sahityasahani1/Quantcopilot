"""Tests for Live Market Sync Remediation endpoints, truthfulness strictness and dynamic factor/alpha payloads."""

import math
import os
import pathlib
import sys

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
for p in (ROOT_DIR, BACKEND_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)


@pytest.fixture(autouse=True)
def _clear_nse_live_cache():
    from app.routers import nse_market
    nse_market._NSE_LIVE_CACHE.clear()
    yield
    nse_market._NSE_LIVE_CACHE.clear()


def _sample_bundle(symbol: str = "RELIANCE"):
    base = 1420.0 if symbol == "RELIANCE" else 2150.0
    return {
        "quote": {
            "last_price": base,
            "prev_close": base - 20.0,
            "open": base - 10.0,
            "high": base + 12.0,
            "low": base - 15.0,
            "volume": 9500000,
            "fifty_two_week_high": base * 1.25,
            "fifty_two_week_low": base * 0.78,
        },
        "closes": [base - 60.0 + i * 1.5 for i in range(40)],
        "fundamentals": {
            "company_name": "Reliance Industries Limited" if symbol == "RELIANCE" else "Tata Consultancy Services Limited",
            "sector": "Energy" if symbol == "RELIANCE" else "Technology",
            "market_cap": 19_200_000_000_000.0,
            "pe_ratio": 24.6,
            "pb_ratio": 3.1,
            "industry_pe": None,
            "debt_to_equity": 0.42,
            "roe": 9.8,
            "eps_ttm": 57.7,
            "dividend_yield": 0.42,
            "available": True,
            "source": "yfinance_info",
        },
        "pcr_ratio": 1.12,
        "max_pain_strike": base - 40.0,
    }


def _patch_live_overview(monkeypatch, sym: str = "RELIANCE"):
    from app.routers import nse_market

    async def _no_pg(pg_pool, clean_sym):
        return None

    monkeypatch.setattr(nse_market, "_get_live_state_tick", lambda clean_sym: None)
    monkeypatch.setattr(nse_market, "_fetch_yahoo_bundle_sync", lambda clean_sym: _sample_bundle(clean_sym))
    monkeypatch.setattr(nse_market, "_fetch_pg_last_candles", _no_pg)
    monkeypatch.setattr(nse_market, "load_symbol_history_df_safe", lambda clean_sym, bars=60: None)
    monkeypatch.setattr(
        nse_market,
        "get_fii_dii_snapshot",
        lambda: {
            "date": "2026-12-23",
            "fii_net": -1120.5,
            "dii_net": 890.25,
            "available": True,
            "source": "nse_fiidiiTradeReact",
            "reason": None,
        },
    )


def test_nse_overview_returns_live_fields_and_circuit_bands(monkeypatch):
    from app.main import app
    from app.routers import nse_market

    _patch_live_overview(monkeypatch)
    client = TestClient(app)

    for sym in ("RELIANCE", "TCS"):
        resp = client.get(f"/api/v1/nse/overview/{sym}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        expected = _sample_bundle(sym)
        assert body["symbol"] == sym
        assert body["exchange"] == "NSE"
        assert body["data_source"] == "yfinance"
        assert body["is_simulated"] is False
        assert body["last_price"] == pytest.approx(expected["quote"]["last_price"])
        assert body["prev_close"] == pytest.approx(expected["quote"]["prev_close"])
        assert body["change"] == pytest.approx(20.0)
        assert body["change_pct"] == pytest.approx(round(20.0 / (expected["quote"]["last_price"] - 20.0) * 100.0, 2))
        # Circuit bands are derived from previous close (10% band), never from synthetic constants
        assert body["circuit_band_pct"] == 10.0
        assert body["lower_circuit"] == pytest.approx(round(expected["quote"]["prev_close"] * 0.9, 2))
        assert body["upper_circuit"] == pytest.approx(round(expected["quote"]["prev_close"] * 1.1, 2))
        assert body["pcr_ratio"] == pytest.approx(expected["pcr_ratio"])
        assert body["max_pain_strike"] == pytest.approx(expected["max_pain_strike"])
        assert body["latest_rsi"] is not None
        assert 0.0 <= body["latest_rsi"] <= 100.0
        assert body["rsi_status"] in ("OVERBOUGHT", "OVERSOLD", "BULLISH", "BEARISH", "NEUTRAL")
        assert body["fundamentals"]["available"] is True
        assert body["fundamentals"]["pe_ratio"] == pytest.approx(24.6)
        assert body["fundamentals"]["industry_pe"] is None
        assert body["fii_dii"]["available"] is True
        assert body["fii_dii"]["fii_net"] == pytest.approx(-1120.5)
        assert body["fii_dii"]["dii_net"] == pytest.approx(890.25)
        assert body["as_of"]

    # Response is served from cache on the second request (Yahoo fetch not repeated)
    calls = {"n": 0}

    def _counting_bundle(clean_sym):
        calls["n"] += 1
        return _sample_bundle(clean_sym)

    monkeypatch.setattr(nse_market, "_fetch_yahoo_bundle_sync", _counting_bundle)
    r1 = client.get("/api/v1/nse/overview/RELIANCE")
    r2 = client.get("/api/v1/nse/overview/RELIANCE")
    assert r1.status_code == 200 and r2.status_code == 200
    assert calls["n"] == 0  # cache hit from previous request


def test_nse_overview_strict_mode_503_and_offline_explicit_unavailable(monkeypatch):
    from app.main import app
    from app.routers import nse_market
    from app.config import settings

    async def _no_pg(pg_pool, clean_sym):
        return None

    def _offline(clean_sym):
        raise RuntimeError("network unreachable in test")

    monkeypatch.setattr(nse_market, "_get_live_state_tick", lambda clean_sym: None)
    monkeypatch.setattr(nse_market, "_fetch_yahoo_bundle_sync", _offline)
    monkeypatch.setattr(nse_market, "_fetch_pg_last_candles", _no_pg)
    monkeypatch.setattr(nse_market, "load_symbol_history_df_safe", lambda clean_sym, bars=60: None)
    monkeypatch.setattr(
        nse_market,
        "get_fii_dii_snapshot",
        lambda: {
            "date": None,
            "fii_net": None,
            "dii_net": None,
            "available": False,
            "source": None,
            "reason": "Live NSE FII/DII feed unavailable: ConnectionError",
        },
    )

    client = TestClient(app)
    monkeypatch.setattr(settings, "DATA_STRICT_MODE", True)
    try:
        r_strict = client.get("/api/v1/nse/overview/RELIANCE")
        assert r_strict.status_code == 503
        assert "DATA_STRICT_MODE" in r_strict.json()["detail"]
    finally:
        monkeypatch.setattr(settings, "DATA_STRICT_MODE", False)

    nse_market._NSE_LIVE_CACHE.clear()
    r_offline = client.get("/api/v1/nse/overview/RELIANCE")
    assert r_offline.status_code == 200, r_offline.text
    body = r_offline.json()
    assert body["last_price"] is None
    assert body["prev_close"] is None
    assert body["change"] is None
    assert body["change_pct"] is None
    assert body["lower_circuit"] is None
    assert body["upper_circuit"] is None
    assert body["fundamentals"]["available"] is False
    assert body["fundamentals"]["market_cap"] is None
    assert body["fii_dii"]["available"] is False
    assert body["fii_dii"]["reason"]
    assert body["data_source"] == "unavailable"
    assert "unavailable" in (body["reason"] or "").lower()

    # Strict mode must also fail closed when the only tick source is simulated
    monkeypatch.setattr(
        nse_market,
        "_get_live_state_tick",
        lambda clean_sym: {"price": 1420.0, "is_simulated": True, "data_source": "simulated_replay"},
    )
    monkeypatch.setattr(settings, "DATA_STRICT_MODE", True)
    nse_market._NSE_LIVE_CACHE.clear()
    try:
        r_sim = client.get("/api/v1/nse/overview/RELIANCE")
        assert r_sim.status_code == 503
        assert "DATA_STRICT_MODE" in r_sim.json()["detail"]
    finally:
        monkeypatch.setattr(settings, "DATA_STRICT_MODE", False)


def test_simulated_tick_never_overrides_real_yahoo_quote(monkeypatch):
    from app.main import app
    from app.routers import nse_market

    _patch_live_overview(monkeypatch)
    monkeypatch.setattr(
        nse_market,
        "_get_live_state_tick",
        lambda clean_sym: {"price": 9999.0, "is_simulated": True, "data_source": "simulated_replay"},
    )
    client = TestClient(app)
    resp = client.get("/api/v1/nse/overview/RELIANCE")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["last_price"] == pytest.approx(1420.0)
    assert body["is_simulated"] is False
    assert body["data_source"] == "yfinance"


def test_fii_dii_live_parser_and_explicit_unavailable(monkeypatch):
    from app.routers import nse_market

    payload = [
        {"date": "19-Dec-2026", "category": "FII/FPI", "buyValue": "100", "sellValue": "80", "netValue": "20"},
        {"date": "19-Dec-2026", "category": "DII", "buyValue": "50", "sellValue": "60", "netValue": "-10"},
        {"date": "18-Dec-2026", "category": "FII/FPI", "netValue": "5"},
        {"date": "18-Dec-2026", "category": "DII", "netValue": "4"},
    ]

    class _FakeResp:
        def __init__(self, payload=None):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class _FakeSession:
        def get(self, url, headers=None, timeout=None):
            if "fiidiiTradeReact" in url:
                return _FakeResp(payload)
            return _FakeResp(None)

    monkeypatch.setattr(nse_market.requests, "Session", _FakeSession)
    parsed = nse_market._fetch_fii_dii_live()
    assert parsed["available"] is True
    assert parsed["date"] == "2026-12-19"
    assert parsed["fii_net"] == pytest.approx(20.0)
    assert parsed["dii_net"] == pytest.approx(-10.0)
    assert parsed["source"] == "nse_fiidiiTradeReact"

    nse_market._NSE_LIVE_CACHE.clear()

    def _fail():
        raise ConnectionError("NSE blocked")

    monkeypatch.setattr(nse_market, "_fetch_fii_dii_live", _fail)
    monkeypatch.setattr(nse_market, "_load_cached_fii_dii", lambda: None)
    snapshot = nse_market.get_fii_dii_snapshot()
    assert snapshot["available"] is False
    assert snapshot["fii_net"] is None
    assert snapshot["dii_net"] is None
    assert "Live NSE FII/DII feed unavailable" in snapshot["reason"]


def test_surveillance_parsers_and_endpoint_status(monkeypatch):
    from app.main import app
    from app.routers import nse_market

    fo_text = (
        "\ufeffSecurities in Ban For Trade Date 28-AUG-2026:\n"
        "1,RELIANCE\n"
        "2,TCS\n"
        "3,RELIANCE\n"
    )
    parsed_ban = nse_market._parse_fo_ban_csv(fo_text)
    assert parsed_ban["ban_date"] == "28-AUG-2026"
    assert parsed_ban["symbols"] == ["RELIANCE", "TCS"]

    asm_text = (
        '\ufeff"SR. NO","SYMBOL","COMPANY NAME","ISIN","ASM STAGE"\n'
        '"Long Term",,,,\n'
        '1,"AAA","AAA Technologies Limited","INE1","LTASM - I (13)"\n'
        '2,"BBB","BBB Limited","INE2","LTASM - II (13)"\n'
        '3,"AAA","AAA Technologies Limited","INE1","LTASM - I (13)"\n'
        '"Short Term",,,,\n'
        '4,"CCC","CCC Limited","INE3","STASM - I (5)"\n'
    )
    asm = nse_market._parse_stage_list_csv(asm_text, "ASM")
    assert [x["symbol"] for x in asm] == ["AAA", "BBB", "CCC"]
    assert asm[0]["stage"] == "ASM_STAGE_1"
    assert asm[0]["stage_label"] == "Long-term ASM Stage I"
    assert asm[1]["stage"] == "ASM_STAGE_2"
    assert asm[2]["stage_label"] == "Short-term ASM Stage I"
    assert asm[2]["framework"] == "ASM"

    gsm_text = (
        '\ufeff"SR. NO","SYMBOL","COMPANY NAME","ISIN","GSM STAGE"\n'
        '1,"AGSTRA","AGS Transact Technologies Limited","INE583L01014","IBC - Receipt & GSM 0 (62)"\n'
        '2,"ASIL","Amit Spinning Industries Limited","INE988A01026","GSM - VI (6)"\n'
    )
    gsm = nse_market._parse_stage_list_csv(gsm_text, "GSM")
    assert len(gsm) == 2
    assert gsm[0]["symbol"] == "AGSTRA" and gsm[0]["stage"] == "GSM_STAGE_0"
    assert gsm[1]["symbol"] == "ASIL" and gsm[1]["stage"] == "GSM_STAGE_6"
    assert gsm[1]["framework"] == "GSM"

    client = TestClient(app)

    # Failure path: explicit feed_available=false and reason; no synthetic scrips
    def _offline(url, timeout=12):
        raise ConnectionError("NSE surveillance endpoint offline")

    monkeypatch.setattr(nse_market, "_http_get_text", _offline)
    nse_market._NSE_LIVE_CACHE.clear()
    r_fail = client.get("/api/v1/nse/surveillance")
    assert r_fail.status_code == 200, r_fail.text
    fail_body = r_fail.json()
    assert fail_body["feed_available"] is False
    assert fail_body["reason"] and "unavailable" in fail_body["reason"].lower()
    assert fail_body["counts"]["total"] == 0
    assert fail_body["asm"] == [] and fail_body["gsm"] == [] and fail_body["fo_ban"] == []
    # Failure should not be cached as a valid feed
    assert "surveillance" not in nse_market._NSE_LIVE_CACHE

    # Live-parser path via mocked HTTP text
    def _fake_http(url, timeout=12):
        if "fo_secban" in url:
            return fo_text
        if "reportASM" in url:
            return asm_text
        if "reportGSM" in url:
            return gsm_text
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(nse_market, "_http_get_text", _fake_http)
    nse_market._NSE_LIVE_CACHE.clear()
    r_ok = client.get("/api/v1/nse/surveillance")
    assert r_ok.status_code == 200, r_ok.text
    ok_body = r_ok.json()
    assert ok_body["feed_available"] is True
    assert ok_body["fo_ban_date"] == "28-AUG-2026"
    assert ok_body["counts"] == {"asm": 3, "gsm": 2, "fo_ban": 2, "total": 7}
    assert ok_body["sources"]["fo_ban"] == "nse_fo_secban_live"
    assert ok_body["sources"]["asm"] == "nse_reportASM_live"
    assert ok_body["sources"]["gsm"] == "nse_reportGSM_live"
    assert "surveillance" in nse_market._NSE_LIVE_CACHE


def test_alpha_factors_are_dynamic_and_l2_requires_live_depth(monkeypatch):
    from app.routers import strategy
    from app.routers import websocket as ws
    from app.schemas import DeepForecastResponseSchema

    n = 80
    closes = [100.0 + i * 0.3 + math.sin(i / 3.0) * 2.0 for i in range(n)]
    volumes = [1_000_000 + (i % 7) * 50_000 for i in range(n)]
    df = pd.DataFrame({
        "Open": [c - 0.4 for c in closes],
        "High": [c + 1.1 for c in closes],
        "Low": [c - 1.2 for c in closes],
        "Close": closes,
        "Volume": volumes,
        "AvgPrice": [c - 0.1 for c in closes],
        "Trades": [12_000 + (i % 5) * 300 for i in range(n)],
        "DelivPct": [45.0 + (i % 4) * 1.5 for i in range(n)],
    })

    # No live L2 tick -> L2 factors must be marked unavailable, never guessed
    monkeypatch.setattr(ws.manager, "live_state", {}, raising=False)
    factors = strategy._build_alpha_factors(
        df,
        [{"feature": "LogReturn_1d", "importancePct": 12.5}, {"feature": "RSI_14", "importancePct": 8.0}],
        "TESTL2",
    )
    assert len(factors) == 18
    ids = [f["id"] for f in factors]
    assert ids == [f"alpha_{i:02d}" for i in range(1, 19)]
    for f in factors:
        assert set(f.keys()) >= {"id", "name", "category", "zScore", "weight", "stance", "desc", "available"}
        assert isinstance(f["available"], bool)
        assert isinstance(f["weight"], float)
        assert f["stance"] in ("BULLISH", "BEARISH", "NEUTRAL")
    by_id = {f["id"]: f for f in factors}
    assert by_id["alpha_01"]["available"] is True
    assert by_id["alpha_01"]["weight"] == pytest.approx(0.125)
    assert by_id["alpha_01"]["zScore"] is not None
    assert by_id["alpha_04"]["weight"] == pytest.approx(0.08)
    assert by_id["alpha_17"]["available"] is False
    assert by_id["alpha_17"]["zScore"] is None
    assert by_id["alpha_18"]["available"] is False

    # Schema accepts the dynamic payload
    schema = DeepForecastResponseSchema(
        symbol="TESTL2",
        currentPrice=closes[-1],
        horizonBars=20,
        dominantTrend="BULLISH",
        trendConfidence=61.5,
        expectedDriftPct=1.2,
        volatilityEnvelopePct=3.4,
        trajectory=[],
        featureImportance=[],
        recentTemporalAttention=[],
        alphaFactors=factors,
        timestamp="2026-12-24T00:00:00Z",
    )
    dumped = schema.model_dump()
    assert len(dumped["alphaFactors"]) == 18

    # Simulated L2 tick must not unlock L2 factors
    monkeypatch.setattr(
        ws.manager,
        "live_state",
        {"TESTL2": {
            "price": 120.0,
            "is_simulated": True,
            "bids": [{"price": 119.9, "qty": 1000}],
            "asks": [{"price": 120.1, "qty": 900}],
        }},
        raising=False,
    )
    sim_l2 = strategy._live_l2_factor_values("TESTL2")
    assert sim_l2 == {}

    # Genuine non-simulated L2 tick unlocks both L2 factors with computed z-scores
    monkeypatch.setattr(
        ws.manager,
        "live_state",
        {"TESTL2": {
            "price": 120.0,
            "is_simulated": False,
            "bids": [{"price": 119.9, "qty": 1500}, {"price": 119.8, "qty": 500}],
            "asks": [{"price": 120.1, "qty": 500}],
        }},
        raising=False,
    )
    live_l2 = strategy._live_l2_factor_values("TESTL2")
    assert set(live_l2.keys()) == {"order_imbalance", "bid_ask_spread"}
    factors_live = strategy._build_alpha_factors(df, [], "TESTL2")
    by_id_live = {f["id"]: f for f in factors_live}
    assert by_id_live["alpha_17"]["available"] is True
    assert by_id_live["alpha_17"]["zScore"] == pytest.approx(live_l2["order_imbalance"])
    assert by_id_live["alpha_18"]["available"] is True
    assert by_id_live["alpha_18"]["zScore"] == pytest.approx(live_l2["bid_ask_spread"])


def test_goal_prediction_endpoint_builds_real_checklist_and_forecast_kwargs(monkeypatch):
    from app.main import app
    from app.routers import fno

    n = 30
    closes = [1000.0 + i * 1.0 for i in range(n)]
    df = pd.DataFrame({
        "Open": closes,
        "High": [c + 5 for c in closes],
        "Low": [c - 5 for c in closes],
        "Close": closes,
        "Volume": [500_000] * n,
    })
    monkeypatch.setattr(fno, "load_symbol_history_df", lambda sym, tail_bars=260: df)

    captured = {}

    class _FakeForecaster:
        def forecast(self, **kwargs):
            captured.update(kwargs)
            start = kwargs["prices"][-1]
            traj = []
            for step in range(1, 21):
                base = start * (1 + 0.004 * step)
                traj.append({
                    "step": step,
                    "timestamp": f"2026-12-{24 + (step % 6):02d}",
                    "basePrice": round(base, 2),
                    "bullishPrice": round(base * 1.03, 2),
                    "bearishPrice": round(base * 0.97, 2),
                    "upperConfidence95": round(base * 1.06, 2),
                    "lowerConfidence95": round(base * 0.94, 2),
                    "upperConfidence80": round(base * 1.03, 2),
                    "lowerConfidence80": round(base * 0.985, 2),
                })
            return {
                "trajectory": traj,
                "dominantTrend": "BULLISH",
                "trendConfidence": 66.0,
                "featureImportance": [{"feature": "LogReturn_1d", "weight": 0.2, "importancePct": 20.0}],
            }

    monkeypatch.setattr(fno, "forecaster_engine", _FakeForecaster())

    client = TestClient(app)
    resp = client.get(
        "/api/v1/fno/goal-prediction/RELIANCE?target_profit=4000&capital=100000&days=5&risk_profile=MODERATE"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["symbol"] == "RELIANCE"
    assert body["currentPrice"] == pytest.approx(1029.0)
    assert len(body["trajectoryPoints"]) == 6  # initial point + 5 horizon days
    assert captured.get("symbol") == "RELIANCE"
    assert captured.get("target_return_pct") == pytest.approx(4.0)
    assert captured.get("timeframe_secs") == 86400
    assert "df" in captured
    assert body["feasibilityDiagnosis"] and "Goal requires" in body["feasibilityDiagnosis"]
    assert isinstance(body["safetyChecklist"], list) and len(body["safetyChecklist"]) == 4
    for item in body["safetyChecklist"]:
        assert set(item.keys()) == {"label", "status", "detail"}
        assert item["status"] in ("PASS", "WARN", "FAIL")
        assert item["detail"]
    assert body["safetyChecklist"][0]["label"] == "Capital protection (stop-loss)"
    assert "Risk-reward" in body["traderActionSummary"]
    # Out-of-range horizon is rejected by backend validation
    bad = client.get("/api/v1/fno/goal-prediction/RELIANCE?days=21")
    assert bad.status_code == 422


def test_production_requires_data_strict_mode():
    from app.config import Settings

    base_kwargs = dict(
        ENVIRONMENT="production",
        POSTGRES_PASSWORD="strong-not-default-password",
        SECRET_KEY="x" * 48,
        AUTH_REQUIRED=True,
        ML_WORKER_URL="http://ml-worker:9000",
        CORS_ORIGINS=["https://app.example.com"],
    )
    s_strict_off = Settings(DATA_STRICT_MODE=False, **base_kwargs)
    with pytest.raises(RuntimeError, match="DATA_STRICT_MODE"):
        s_strict_off.validate_production_settings()

    s_strict_on = Settings(DATA_STRICT_MODE=True, **base_kwargs)
    s_strict_on.validate_production_settings()

    # Staging keeps existing contract (strict mode enforced in production only)
    s_staging = Settings(DATA_STRICT_MODE=False, **{**base_kwargs, "ENVIRONMENT": "staging"})
    s_staging.validate_production_settings()


def test_demo_customer_bypass_is_development_only(monkeypatch):
    from fastapi import HTTPException
    from app.config import settings
    from app.routers.portfolio import verify_customer_access

    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert verify_customer_access("cust_sahitya", None) == "cust_sahitya"
    assert verify_customer_access("cust_demo", None) == "cust_demo"

    for env in ("staging", "production"):
        monkeypatch.setattr(settings, "ENVIRONMENT", env)
        for cid in ("cust_sahitya", "cust_demo", "cust_other"):
            with pytest.raises(HTTPException) as exc_info:
                verify_customer_access(cid, None)
            assert exc_info.value.status_code == 401
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")


def test_live_market_sync_frontend_removed_hardcoded_fallbacks():
    forbidden_by_file = {
        "frontend/components/Header.tsx": ["24144.10", "50820.25", "23450.10", "77204.66", "12.85", "defaultPrice", "defaultPts", "defaultPct"],
        "frontend/components/fno/TopTickerStrip.tsx": ["DEFAULT_INDICES", "24144", "22759", "50820", "SIMULATED / DELAYED REFERENCE"],
        "frontend/components/fno/TradingTerminal.tsx": ["24144.10", "livePriceRef"],
        "frontend/components/fno/MarketDepthWatchlist.tsx": ["defaultPrice", "defaultChange", "0.38", "0.14", "+0.45", "MODERATE"],
        "frontend/components/trading/AlphaForecasterView.tsx": ["eighteenAlphas", "2480", "74.2", "2.4", "0.965", "1.052", "1 : 2.8", "0.214", "1.42"],
        "frontend/components/trading/IndicatorsSubPanel.tsx": ["Static fallback", "No indicator history loaded"],
        "frontend/components/trading/GrowwOverviewDrawer.tsx": ["|| 2400", "0.982", "1.018", "0.72", "1.28", "12.4M", "STRONG BUY", "1.24", "62.8", "26.4", "3.82", "28.1", "18.6", "88.40", "1.25", "1450", "820", "SIMULATED / DELAYED REFERENCE"],
        "frontend/components/trading/GoalMatcherDrawer.tsx": ["synthetic", "PredictionScenarioPointSchema"],
        "frontend/components/trading/SebiSurveillanceView.tsx": ["SURVEILLANCE_SCRIPS", "SEBI_CIRCULARS"],
    }
    for rel, patterns in forbidden_by_file.items():
        fp = pathlib.Path(ROOT_DIR) / rel
        text = fp.read_text(encoding="utf-8")
        for pat in patterns:
            if rel.endswith("TopTickerStrip.tsx") and pat == "SIMULATED / DELAYED REFERENCE":
                assert pat in text, f"{rel} must show uniform simulated badge"
                continue
            if rel.endswith("IndicatorsSubPanel.tsx") and pat == "No indicator history loaded":
                assert pat in text, f"{rel} must show explicit empty-indicator state"
                continue
            if rel.endswith("GrowwOverviewDrawer.tsx") and pat == "SIMULATED / DELAYED REFERENCE":
                assert pat in text, f"{rel} must show uniform simulated badge"
                continue
            assert pat not in text, f"Forbidden hardcoded fallback '{pat}' still present in {rel}"

    # Uniform simulated badge is present on all required surfaces
    assert "is_simulated" in (pathlib.Path(ROOT_DIR) / "frontend/components/fno/OptionChain.tsx").read_text(encoding="utf-8")
    option_chain_text = (pathlib.Path(ROOT_DIR) / "frontend/components/fno/OptionChain.tsx").read_text(encoding="utf-8")
    assert "SIMULATED / DELAYED REFERENCE" in option_chain_text

    # Demo password hints/defaults are gated by development env
    login_text = (pathlib.Path(ROOT_DIR) / "frontend/components/CustomerLoginModal.tsx").read_text(encoding="utf-8")
    assert 'process.env.NODE_ENV === "development"' in login_text
    assert 'Hint: Demo accounts use &quot;quant123&quot;' in login_text

    # New endpoints are consumed by the UI
    assert "/api/v1/nse/overview/" in (pathlib.Path(ROOT_DIR) / "frontend/components/trading/GrowwOverviewDrawer.tsx").read_text(encoding="utf-8")
    assert "/api/v1/fno/goal-prediction/" in (pathlib.Path(ROOT_DIR) / "frontend/components/trading/GoalMatcherDrawer.tsx").read_text(encoding="utf-8")
    assert "/api/v1/nse/surveillance" in (pathlib.Path(ROOT_DIR) / "frontend/components/trading/SebiSurveillanceView.tsx").read_text(encoding="utf-8")
