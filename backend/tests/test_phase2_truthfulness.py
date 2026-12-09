"""Phase 2 Truthfulness, Strict-Mode HTTP 503, Binary Wire Decoder & Pattern Exit-Gate Tests."""

import importlib
import os
import pathlib
import re
import struct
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

from ml_service.broker_adapters import DhanBinaryDecoder, KiteBinaryDecoder, SimulatedReplayFeed
from ml_service.pattern_detector import ChartPatternDetector


FORBIDDEN_PATTERNS_STRICT = [
    "np.random",
    "random.gauss",
    "random.uniform",
    "BASE_PRICES",
    "SPOT_PRICE_MAP",
    "UNIVERSE_DEFINITIONS",
    "18200.0",
    "13200.0",
    "28-AUG-2026",
]


def test_zero_synthetic_constants_in_routers_and_frontend():
    targets = [
        pathlib.Path(BACKEND_DIR) / "app" / "routers" / "websocket.py",
        pathlib.Path(BACKEND_DIR) / "app" / "routers" / "nse_market.py",
        pathlib.Path(BACKEND_DIR) / "app" / "routers" / "fno.py",
        pathlib.Path(BACKEND_DIR) / "app" / "routers" / "portfolio.py",
        pathlib.Path(BACKEND_DIR) / "app" / "routers" / "strategy.py",
        pathlib.Path(ROOT_DIR) / "frontend" / "store" / "usePortfolioStore.ts",
        pathlib.Path(ROOT_DIR) / "frontend" / "components" / "fno" / "OptionChain.tsx",
        pathlib.Path(ROOT_DIR) / "frontend" / "components" / "StrategyLab.tsx",
    ]
    for fp in targets:
        text = fp.read_text(encoding="utf-8")
        for pat in FORBIDDEN_PATTERNS_STRICT:
            assert pat not in text, f"Forbidden synthetic pattern '{pat}' found in {fp}"
        if fp.name in ("portfolio.py", "IndianMarketWidget.tsx", "WatchlistAuditView.tsx"):
            assert not re.search(r"(?<![0-9.])1000\.0(?![0-9])", text), f"Literal 1000.0 found in {fp}"
        if fp.name in ("portfolio.py", "usePortfolioStore.ts", "StrategyLab.tsx"):
            assert not re.search(r"(?<![0-9.])2\.85(?![0-9])", text), f"Literal 2.85 found in {fp}"


def test_strict_mode_returns_503_when_live_feeds_unavailable(monkeypatch):
    monkeypatch.setenv("DATA_STRICT_MODE", "true")
    import app.config as cfg
    monkeypatch.setattr(cfg.settings, "DATA_STRICT_MODE", True)

    from app.main import app
    client = TestClient(app)

    # /nse/tickers must raise 503 when Redis cache is empty/offline in strict mode
    r_tickers = client.get("/api/v1/nse/tickers")
    assert r_tickers.status_code == 503

    # /fno/chain and /fno/depth must fail closed with 503 in strict mode when live broker quotes unavailable
    r_depth = client.get("/api/v1/fno/depth/RELIANCE")
    assert r_depth.status_code == 503

    r_quote = client.get("/api/v1/portfolio/yfinance-quote/INVALID_NOEXIST_999")
    assert r_quote.status_code == 503

    # /nse/market-status & /fno/expiries remain operational and valid
    r_status = client.get("/api/v1/nse/market-status")
    assert r_status.status_code == 200
    assert r_status.json()["status"] in ("OPEN", "CLOSED", "PRE_OPEN", "POST_CLOSE", "WEEKEND", "HOLIDAY")

    r_exp = client.get("/api/v1/fno/expiries/NIFTY%2050")
    assert r_exp.status_code == 200
    exps = r_exp.json()["expiries"]
    assert len(exps) >= 1 and "expiry_str" in exps[0]


def test_kite_and_dhan_binary_decoders_and_sim_gate(monkeypatch):
    # Kite binary frame: 1 packet, 44-byte quote mode
    token = 738561
    vals = [
        token,
        int(298550),   # ltp = 2985.50
        15,            # last_qty
        int(297000),   # avg_price
        1250000,       # volume
        40000,         # buy_qty
        35000,         # sell_qty
        int(296000),   # open
        int(299500),   # high
        int(295000),   # low
        int(295500),   # prev_close
    ]
    pkt = struct.pack(">11i", *vals)
    frame = struct.pack(">HH", 1, len(pkt)) + pkt
    dec = KiteBinaryDecoder({token: "RELIANCE"})
    ticks = dec.decode_frame(frame)
    assert len(ticks) == 1
    assert ticks[0]["symbol"] == "RELIANCE"
    assert abs(ticks[0]["price"] - 2985.50) < 1e-6
    assert ticks[0]["is_simulated"] is False

    # Dhan binary frame: Quote packet (resp code 4)
    hdr = struct.pack("<BHBI", 4, 50, 1, 1333)
    body = struct.pack("<fHfIIffffff", 1620.25, 10, 1700000000, 1610, 900000, 8000, 9000, 1605.0, 1600.0, 1630.0, 1598.0)
    dhan_dec = DhanBinaryDecoder({"1333": "HDFCBANK"})
    dticks = dhan_dec.decode_frame(hdr + body)
    assert len(dticks) == 1
    assert dticks[0]["symbol"] == "HDFCBANK"
    assert abs(dticks[0]["price"] - 1620.25) < 1e-4

    # SimulatedReplayFeed strictly blocked in production
    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(RuntimeError):
        SimulatedReplayFeed()


def test_atr_pattern_detector_all_classes():
    det = ChartPatternDetector()
    # Construct synthetic Double Bottom + high volume breakout dataframe
    n = 60
    closes = np.linspace(100.0, 104.0, n)
    # Create dip 1 at idx 15, bounce at idx 25, dip 2 at idx 35, breakout at idx 59
    closes[12:19] = [101, 98, 95, 92, 95, 98, 100]
    closes[22:28] = [102, 104, 105, 106, 104, 102]
    closes[32:39] = [100, 97, 94, 92.2, 95, 98, 101]
    closes[-3:] = [105.5, 106.5, 108.0]
    df = pd.DataFrame({
        "time": np.arange(n) * 86400,
        "Open": closes - 0.5,
        "High": closes + 1.2,
        "Low": closes - 1.2,
        "Close": closes,
        "Volume": np.append(np.full(n - 1, 100000), [250000]),
    })
    pats = det.detect_patterns(df, "TEST")
    assert isinstance(pats, list)
    assert len(pats) >= 1
    assert any(p["volume_confirmed"] is True for p in pats)
