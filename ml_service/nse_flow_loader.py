"""
QuantCopilot AI - Tier 1 NSE F&O Bhavcopy & FII/DII Causal Flow Loaders

Downloads daily NSE FII/DII cash-market flow reports and F&O bhavcopies into
``ml_service/data_cache/macro/`` and derives market-wide derivatives flow
features:

* ``FII_DII.csv``    - daily FII/FPI and DII buy / sell / net values (Rs crore)
* ``FO_SUMMARY.csv`` - daily F&O put-call ratio (OI + volume), total open
  interest, futures open interest and market-wide futures basis %.

``load_cached_flow_df()`` reads only the cached CSVs (zero network I/O) and
applies a strict one-trading-day causal lag (``shift(1)``) so a bar dated T can
only ever see flow information that was public *before* T opened. This
eliminates lookahead leakage: the FII/DII and F&O reports are published after
market close on T, so the signed-off value for T is only usable from T+1.
"""

from __future__ import annotations

import io
import logging
import os
import time
import zipfile
from datetime import datetime
from typing import Dict, Optional

import pandas as pd
import requests

logger = logging.getLogger("nse_flow_loader")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
MACRO_CACHE_DIR = os.path.join(DATA_CACHE_DIR, "macro")
FII_DII_PATH = os.path.join(MACRO_CACHE_DIR, "FII_DII.csv")
FO_SUMMARY_PATH = os.path.join(MACRO_CACHE_DIR, "FO_SUMMARY.csv")

NSE_HOME_URL = "https://www.nseindia.com"
FII_DII_API_URL = "https://www.nseindia.com/api/fiidiiTradeReact"
# UDiFF unified bhavcopy (current format, from 2023 onwards).
FO_UDIFF_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
# Legacy F&O bhavcopy archive (pre-2023 format).
FO_LEGACY_URL = "https://archives.nseindia.com/content/historical/DERIVATIVES/{yyyy}/{mon}/fo{ddmon}{yyyy}bhav.csv.zip"

NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "application/json, text/plain, */*",
    "Referer": NSE_HOME_URL + "/",
}

FII_DII_COLUMNS = ["Date", "fii_buy", "fii_sell", "fii_net", "dii_buy", "dii_sell", "dii_net"]
FO_SUMMARY_COLUMNS = [
    "Date",
    "pcr_oi",
    "pcr_vol",
    "total_oi",
    "call_oi",
    "put_oi",
    "fut_oi",
    "fut_count",
    "fut_basis_pct",
]

NSE_EPOCH = datetime(2026, 1, 1)


# ---------------------------------------------------------------------------
# HTTP helpers (graceful: every network failure is logged and swallowed)
# ---------------------------------------------------------------------------
def _http_get(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: float = 20.0,
    retries: int = 1,
    headers: Optional[dict] = None,
) -> requests.Response:
    """GET with one rate-limit aware retry. Raises on unrecoverable failure."""
    sess = session or requests.Session()
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            resp = sess.get(url, headers=headers or NSE_HEADERS, timeout=timeout)
            if resp.status_code in (429, 403, 503):
                # Rate limited / blocked: back off once before giving up.
                if attempt < retries:
                    logger.warning("NSE rate limited (%s) for %s; backing off", resp.status_code, url)
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise requests.HTTPError(f"HTTP {resp.status_code} for {url}")
            resp.raise_for_status()
            return resp
        except Exception as exc:  # noqa: BLE001 - offline / DNS / timeout
            last_exc = exc
            if attempt < retries:
                time.sleep(1.0 * (attempt + 1))
                continue
    raise RuntimeError(f"GET failed for {url}: {last_exc}")


def _to_float(value) -> float:
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return float("nan")


def _first_present(df: pd.DataFrame, aliases) -> Optional[str]:
    for alias in aliases:
        if alias in df.columns:
            return alias
    return None


def _normalise_columns(df: pd.DataFrame) -> pd.DataFrame:
    rename = {}
    for col in df.columns:
        key = str(col).strip().upper().replace(" ", "_").replace("-", "_")
        rename[col] = key
    return df.rename(columns=rename)


# ---------------------------------------------------------------------------
# FII / DII cash-market flows
# ---------------------------------------------------------------------------
def _normalise_fii_dii_payload(payload) -> pd.DataFrame:
    """Converts the NSE fiidiiTradeReact JSON list into the FII_DII schema."""
    rows: Dict[str, dict] = {}
    if not isinstance(payload, list):
        return pd.DataFrame(columns=FII_DII_COLUMNS)

    for item in payload:
        if not isinstance(item, dict):
            continue
        raw_date = item.get("date")
        if raw_date is None:
            continue
        ts = pd.to_datetime(raw_date, errors="coerce", dayfirst=True)
        if pd.isna(ts):
            continue
        category = str(item.get("category", "")).upper()
        buy = _to_float(item.get("buyValue"))
        sell = _to_float(item.get("sellValue"))
        net = _to_float(item.get("netValue"))
        if pd.isna(net) and not (pd.isna(buy) or pd.isna(sell)):
            net = buy - sell
        if "FII" in category or "FPI" in category:
            prefix = "fii"
        elif "DII" in category:
            prefix = "dii"
        else:
            continue
        date_key = ts.strftime("%Y-%m-%d")
        row = rows.setdefault(date_key, {"Date": date_key})
        row[f"{prefix}_buy"] = buy
        row[f"{prefix}_sell"] = sell
        row[f"{prefix}_net"] = net

    if not rows:
        return pd.DataFrame(columns=FII_DII_COLUMNS)
    out = pd.DataFrame(list(rows.values()))
    for col in FII_DII_COLUMNS:
        if col not in out.columns:
            out[col] = float("nan")
    return out[FII_DII_COLUMNS].sort_values("Date").reset_index(drop=True)


def download_fii_dii_cache(session: Optional[requests.Session] = None) -> Dict[str, int]:
    """
    Fetches the NSE daily FII/DII cash flow report and merges it into
    ``data_cache/macro/FII_DII.csv``.

    Graceful offline/rate-limit behaviour: on any network or parse failure the
    existing cache is preserved untouched and ``{"status": "offline"}`` is
    returned instead of raising.
    """
    os.makedirs(MACRO_CACHE_DIR, exist_ok=True)
    result: Dict[str, int] = {"rows": 0, "updated": 0, "status": "offline"}

    try:
        sess = session or requests.Session()
        # Warm the NSE cookie jar; the JSON API rejects cold clients.
        try:
            sess.get(NSE_HOME_URL, headers=NSE_HEADERS, timeout=15)
        except Exception as exc:  # noqa: BLE001
            logger.warning("NSE home warmup failed (continuing): %s", exc)
        resp = _http_get(FII_DII_API_URL, session=sess, timeout=20)
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("FII/DII download failed, keeping cache if present: %s", exc)
        return result

    fresh = _normalise_fii_dii_payload(payload)
    if fresh.empty:
        logger.warning("FII/DII payload contained no usable rows")
        return result

    merged = fresh
    if os.path.exists(FII_DII_PATH):
        try:
            cached = pd.read_csv(FII_DII_PATH)
            cached["Date"] = pd.to_datetime(cached["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            cached = cached.dropna(subset=["Date"])
            merged = pd.concat([cached, fresh], ignore_index=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Corrupt FII_DII cache, rewriting from fresh payload: %s", exc)

    merged = (
        merged.drop_duplicates(subset=["Date"], keep="last")
        .sort_values("Date")
        .reset_index(drop=True)
    )
    merged.to_csv(FII_DII_PATH, index=False)
    result.update(rows=len(merged), updated=len(fresh), status="ok")
    logger.info("FII_DII cache: %d rows (%s..%s)", len(merged), merged["Date"].iloc[0], merged["Date"].iloc[-1])
    return result


# ---------------------------------------------------------------------------
# F&O bhavcopy parsing -> market-wide derivatives summary
# ---------------------------------------------------------------------------
_DATE_ALIASES = ("TRADDT", "TRAD_DT", "TIMESTAMP", "DATE", "TRADE_DATE", "BIZDT")
_INSTRUMENT_ALIASES = ("FININSTRMTP", "FININSTRM_TP", "INSTRUMENT", "INSTRUMENT_TYPE", "FININSTRM_ID")
_SYMBOL_ALIASES = ("TCKRSYMB", "SYMBOL", "TCKRSYMBOL")
_EXPIRY_ALIASES = ("XPRYDT", "EXPIRY_DT", "EXPIRY_DATE", "FININSTRMACTLXPRYDT")
_STRIKE_ALIASES = ("STRKPRIC", "STRIKE_PR", "STRIKE_PRICE", "STRIKE")
_OPTION_TYPE_ALIASES = ("OPTNTP", "OPTION_TYP", "OPTION_TYPE")
_OI_ALIASES = ("OPNINTRST", "OPEN_INT", "OPEN_INTEREST", "OI")
_VOLUME_ALIASES = ("TTLTRADGVOL", "CONTRACTS", "TTL_TRADING_VOL", "VOLUME", "TOTAL_TRADED_VOLUME")
_CLOSE_ALIASES = ("CLSPRIC", "CLOSE", "CLOSE_PRICE")
_UNDERLYING_ALIASES = ("UNDRLYGPRIC", "UNDERLYING", "UNDERLYING_PRICE", "SPOT_PRICE")


def _parse_bhavcopy_dates(values) -> pd.Series:
    """
    Parses a bhavcopy date column that may mix ISO (``2024-01-08``, UDiFF) and
    ``DD-MMM-YYYY`` (legacy) layouts. ISO values are parsed without
    ``dayfirst`` so day and month cannot be swapped.
    """
    text = pd.Series(values).astype(str).str.strip()
    out = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    iso = text.str.match(r"^\d{4}-\d{1,2}-\d{1,2}")
    if iso.any():
        out.loc[iso] = pd.to_datetime(text[iso], errors="coerce")
    legacy = ~iso
    if legacy.any():
        out.loc[legacy] = pd.to_datetime(text[legacy], errors="coerce", dayfirst=True)
    return out


def _classify_instrument(instrument: pd.Series):
    inst = instrument.astype(str).str.upper().str.strip()
    is_fut = inst.str.contains("FUT", na=False) | inst.isin(["IDF", "STF"])
    is_opt = inst.str.contains("OPT", na=False) | inst.isin(["IDO", "STO"])
    return is_fut, is_opt


def _extract_option_type(df: pd.DataFrame, option_type_col: Optional[str], symbol_col: Optional[str]) -> pd.Series:
    if option_type_col is not None:
        opt = df[option_type_col].astype(str).str.upper().str.strip()
    else:
        opt = pd.Series([""] * len(df), index=df.index)
    if symbol_col is not None:
        sym = df[symbol_col].astype(str).str.upper().str.strip()
        missing = ~opt.isin(["CE", "PE"])
        opt = opt.where(~missing, sym.str.extract(r"(CE|PE)$", expand=False).fillna(""))
    return opt


def parse_fo_bhavcopy_df(df: Optional[pd.DataFrame]) -> pd.DataFrame:
    """
    Parses one daily F&O bhavcopy (UDiFF or legacy layout) into a single-row
    market summary: market-wide PCR (OI and volume), total OI, futures OI/count
    and the equal-weighted futures basis in percent.

    Returns an empty DataFrame with the ``FO_SUMMARY`` schema when the input is
    empty or lacks the minimum required columns (never raises).
    """
    empty = pd.DataFrame(columns=FO_SUMMARY_COLUMNS)
    if df is None or len(df) == 0:
        return empty

    work = _normalise_columns(df.copy())
    date_col = _first_present(work, _DATE_ALIASES)
    inst_col = _first_present(work, _INSTRUMENT_ALIASES)
    if date_col is None or inst_col is None:
        logger.warning("F&O bhavcopy missing date/instrument columns: %s", list(df.columns))
        return empty

    oi_col = _first_present(work, _OI_ALIASES)
    vol_col = _first_present(work, _VOLUME_ALIASES)
    close_col = _first_present(work, _CLOSE_ALIASES)
    und_col = _first_present(work, _UNDERLYING_ALIASES)
    strike_col = _first_present(work, _STRIKE_ALIASES)
    expiry_col = _first_present(work, _EXPIRY_ALIASES)
    symbol_col = _first_present(work, _SYMBOL_ALIASES)
    option_type_col = _first_present(work, _OPTION_TYPE_ALIASES)

    work["_date"] = _parse_bhavcopy_dates(work[date_col])
    work = work.dropna(subset=["_date"])
    if work.empty:
        return empty

    work["_oi"] = pd.to_numeric(work[oi_col], errors="coerce").fillna(0.0) if oi_col else 0.0
    work["_vol"] = pd.to_numeric(work[vol_col], errors="coerce").fillna(0.0) if vol_col else 0.0
    work["_close"] = pd.to_numeric(work[close_col], errors="coerce") if close_col else float("nan")
    work["_und"] = pd.to_numeric(work[und_col], errors="coerce") if und_col else float("nan")
    if strike_col:
        work["_strike"] = pd.to_numeric(work[strike_col], errors="coerce")
    else:
        work["_strike"] = float("nan")
    if expiry_col:
        work["_expiry"] = _parse_bhavcopy_dates(work[expiry_col])
    else:
        work["_expiry"] = pd.NaT

    work["_is_fut"], work["_is_opt"] = _classify_instrument(work[inst_col])
    work["_opt_type"] = _extract_option_type(work, option_type_col, symbol_col)

    rows = []
    for ts, grp in work.groupby("_date", sort=True):
        opts = grp[grp["_is_opt"]]
        call_oi = float(opts.loc[opts["_opt_type"] == "CE", "_oi"].sum())
        put_oi = float(opts.loc[opts["_opt_type"] == "PE", "_oi"].sum())
        call_vol = float(opts.loc[opts["_opt_type"] == "CE", "_vol"].sum())
        put_vol = float(opts.loc[opts["_opt_type"] == "PE", "_vol"].sum())

        futs = grp[grp["_is_fut"]]
        basis = pd.Series(dtype=float)
        valid = futs[["_close", "_und"]].dropna()
        valid = valid[valid["_und"] != 0]
        if not valid.empty:
            basis = ((valid["_close"] - valid["_und"]) / valid["_und"] * 100.0).replace(
                [float("inf"), float("-inf")], float("nan")
            ).dropna()

        rows.append(
            {
                "Date": pd.Timestamp(ts).strftime("%Y-%m-%d"),
                "pcr_oi": (put_oi / call_oi) if call_oi > 0 else float("nan"),
                "pcr_vol": (put_vol / call_vol) if call_vol > 0 else float("nan"),
                "total_oi": float(grp["_oi"].sum()),
                "call_oi": call_oi,
                "put_oi": put_oi,
                "fut_oi": float(futs["_oi"].sum()),
                "fut_count": int(len(futs)),
                "fut_basis_pct": float(basis.mean()) if not basis.empty else float("nan"),
            }
        )

    if not rows:
        return empty
    out = pd.DataFrame(rows, columns=FO_SUMMARY_COLUMNS).sort_values("Date").reset_index(drop=True)
    return out


def _read_bhavcopy_bytes(content: bytes) -> Optional[pd.DataFrame]:
    """Reads a raw NSE bhavcopy CSV or ZIP payload into a DataFrame."""
    try:
        if content[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
                if not names:
                    return None
                with archive.open(names[0]) as fh:
                    return pd.read_csv(fh)
        return pd.read_csv(io.BytesIO(content))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed reading bhavcopy payload: %s", exc)
        return None


def _fo_bhavcopy_urls(day: pd.Timestamp):
    yyyymmdd = day.strftime("%Y%m%d")
    yield FO_UDIFF_URL.format(yyyymmdd=yyyymmdd)
    yield FO_LEGACY_URL.format(
        yyyy=day.strftime("%Y"),
        mon=day.strftime("%b").upper(),
        ddmon=day.strftime("%d%b").upper(),
        yyyymmdd=yyyymmdd,
    )


def download_fo_bhavcopy_summary(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    lookback_days: int = 10,
    session: Optional[requests.Session] = None,
    sleep_sec: float = 0.4,
) -> Dict[str, int]:
    """
    Downloads daily F&O bhavcopies for the requested window and writes/merges
    the derived market summary into ``data_cache/macro/FO_SUMMARY.csv``.

    Dates already cached are skipped. Every per-day network/parse failure is
    logged and skipped (offline / rate-limit safe); already-cached rows are
    never lost.
    """
    os.makedirs(MACRO_CACHE_DIR, exist_ok=True)
    result = {"days": 0, "failed": 0, "rows": 0, "status": "ok"}

    end_ts = pd.Timestamp(end_date) if end_date else pd.Timestamp.today().normalize()
    if start_date:
        start_ts = pd.Timestamp(start_date)
    else:
        start_ts = end_ts - pd.Timedelta(days=max(lookback_days, 1) * 2)
    calendar = pd.bdate_range(start_ts, end_ts)
    if len(calendar) > (lookback_days if not start_date else len(calendar)):
        calendar = calendar[-lookback_days:]

    cached_dates = set()
    if os.path.exists(FO_SUMMARY_PATH):
        try:
            cached = pd.read_csv(FO_SUMMARY_PATH)
            cached["Date"] = pd.to_datetime(cached["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            cached_dates = set(cached["Date"].dropna())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Corrupt FO_SUMMARY cache ignored for de-dupe: %s", exc)

    sess = session or requests.Session()
    fresh_frames = []
    for day in calendar:
        iso = day.strftime("%Y-%m-%d")
        if iso in cached_dates:
            continue
        parsed = None
        for url in _fo_bhavcopy_urls(day):
            try:
                resp = _http_get(url, session=sess, timeout=30)
                raw = _read_bhavcopy_bytes(resp.content)
                if raw is not None and not raw.empty:
                    parsed = parse_fo_bhavcopy_df(raw)
                    if parsed is not None and not parsed.empty:
                        break
            except Exception as exc:  # noqa: BLE001 - 404s, offline, rate limits
                logger.debug("F&O bhavcopy unavailable for %s at %s: %s", iso, url, exc)
        if parsed is not None and not parsed.empty:
            fresh_frames.append(parsed)
            result["days"] += 1
            logger.info("F&O summary cached for %s (PCR_OI=%.3f)", iso, parsed["pcr_oi"].iloc[0])
        else:
            result["failed"] += 1
        time.sleep(sleep_sec)

    merged = pd.concat(fresh_frames, ignore_index=True) if fresh_frames else pd.DataFrame(columns=FO_SUMMARY_COLUMNS)
    if os.path.exists(FO_SUMMARY_PATH):
        try:
            cached = pd.read_csv(FO_SUMMARY_PATH)
            cached["Date"] = pd.to_datetime(cached["Date"], errors="coerce").dt.strftime("%Y-%m-%d")
            cached = cached.dropna(subset=["Date"])
            merged = pd.concat([cached, merged], ignore_index=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Corrupt FO_SUMMARY cache, rewriting fresh rows only: %s", exc)

    if not merged.empty:
        merged = (
            merged.drop_duplicates(subset=["Date"], keep="last")
            .sort_values("Date")
            .reset_index(drop=True)
        )
        merged.to_csv(FO_SUMMARY_PATH, index=False)
    result["rows"] = len(merged)
    return result


# ---------------------------------------------------------------------------
# Causal cache reader (strict T-1 lag, zero lookahead)
# ---------------------------------------------------------------------------
def load_cached_flow_df(apply_lag: bool = True) -> pd.DataFrame:
    """
    Loads ``FII_DII.csv`` + ``FO_SUMMARY.csv`` from disk and merges them on
    Date. With ``apply_lag=True`` (the default and the only safe training /
    inference mode) every feature column is shifted by exactly one trading day,
    so the row for date T contains only information published on or before T-1.
    Returns an empty DataFrame when no cache exists.
    """
    merged: Optional[pd.DataFrame] = None
    for path in (FII_DII_PATH, FO_SUMMARY_PATH):
        if not os.path.exists(path):
            continue
        try:
            part = pd.read_csv(path)
            if "Date" not in part.columns:
                continue
            part["Date"] = pd.to_datetime(part["Date"], errors="coerce")
            part = part.dropna(subset=["Date"]).drop_duplicates(subset=["Date"], keep="last")
            if part.empty:
                continue
            merged = part if merged is None else pd.merge(merged, part, on="Date", how="outer")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Corrupt flow cache file %s: %s", path, exc)

    if merged is None or merged.empty:
        return pd.DataFrame(columns=["Date"])

    merged = merged.sort_values("Date").reset_index(drop=True)
    value_cols = [c for c in merged.columns if c != "Date"]
    if apply_lag and value_cols:
        # Strict causal lag: row T only sees T-1 flow data. No ffill/bfill.
        merged[value_cols] = merged[value_cols].shift(1)
    merged["Date"] = merged["Date"].dt.strftime("%Y-%m-%d")
    return merged


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    print("FII/DII:", download_fii_dii_cache())
    print("F&O summary:", download_fo_bhavcopy_summary())
