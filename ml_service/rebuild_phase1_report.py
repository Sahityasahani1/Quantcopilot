"""
Rebuild the Phase 1 OOS report from cached OOF arrays and saved checkpoints.

This lets us re-evaluate the exit gate after execution-rule / tactical-portfolio
changes without re-running the full (~35 min) training pipeline. Horizon metrics
are recomputed from ``checkpoints/oof_cache.npz``; the DRL stance distribution and
tactical portfolio are recomputed with the real production code paths using the
saved agent checkpoints. Components unaffected by those changes (CQR calibration,
meta-labeling stats, PPO training stats, Optuna params) are preserved.

Usage:
    python -m ml_service.rebuild_phase1_report
"""

from __future__ import annotations

import glob
import json
import math
import os
import shutil
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from ml_service.drl_policy import DRLExecutionSimulator
from ml_service.tune_and_train import (
    ANCHOR_HORIZONS,
    CHECKPOINTS_DIR,
    DATA_CACHE_DIR,
    INDEX_SYMS,
    REPORT_PATH,
    _evaluate_cross_asset_tactical_portfolio,
)
from ml_service.validation import directional_accuracy, pinball_loss, spearman_rank_ic

CACHE_PATH = os.path.join(CHECKPOINTS_DIR, "oof_cache.npz")
ACTION_KEYS = ["BUY_LONG", "SELL_SHORT", "HOLD_WAIT", "HEDGE_REDUCE"]


def _pct(counts: dict) -> dict:
    tot = max(1.0, float(sum(counts.values())))
    return {k: round(v / tot * 100.0, 2) for k, v in counts.items()}


def _horizon_metrics(cache) -> dict:
    out = {}
    for h in ANCHOR_HORIZONS:
        y_true = cache[f"h{h}_y_true"].astype(float)
        y_raw = cache[f"h{h}_y_raw"].astype(float)
        drift = cache[f"h{h}_drift"].astype(float)
        q50 = cache[f"h{h}_q50"].astype(float)
        dates = cache[f"h{h}_dates"].astype(str)

        ic_res = spearman_rank_ic(q50, y_true, dates)
        raw_pred = drift + 0.015 * math.sqrt(float(h)) * q50
        da_raw = directional_accuracy(raw_pred, y_raw)
        valid_rp = np.isfinite(raw_pred) & np.isfinite(y_raw)
        if valid_rp.sum() > 20:
            q_med = np.quantile(np.abs(raw_pred[valid_rp]), 0.50)
            hi = valid_rp & (np.abs(raw_pred) >= q_med)
            da_conf = directional_accuracy(raw_pred[hi], y_raw[hi])
        else:
            da_conf = da_raw
        valid_y = np.isfinite(y_raw)
        base_up = float(np.mean(y_raw[valid_y] > 0.0)) if valid_y.sum() else 0.5

        out[f"h{h}"] = {
            **ic_res,
            "directional_accuracy_cs": round(directional_accuracy(q50, y_true), 4),
            "directional_accuracy": round(da_raw, 4),
            "directional_accuracy_confident": round(da_conf, 4),
            "base_rate_up": round(base_up, 4),
            "pinball_50": round(pinball_loss(y_true, q50, 0.50), 5),
            "weights": [round(float(x), 4) for x in cache[f"h{h}_weights"]],
        }
    return out


def _build_panel(cache) -> pd.DataFrame:
    n = len(cache["h1_y_raw"])
    return pd.DataFrame({
        "Date": cache["h1_dates"].astype(str),
        "Symbol": cache["h1_syms"].astype(str),
        "p1": cache["h1_q50"].astype(float),
        "p5": cache["h5_q50"].astype(float),
        "p20": cache["h20_q50"].astype(float),
        "raw_ret_h1": cache["h1_y_raw"].astype(float),
        "vix_norm": np.asarray(cache["vix_norm"][:n], dtype=float),
        "sigma_t": cache["h1_sigma"].astype(float),
    })


def _eval_symbols() -> tuple[dict, dict, dict, list, int, int]:
    sim = DRLExecutionSimulator()
    stance = {k: 0.0 for k in ACTION_KEYS}
    policy = {k: 0.0 for k in ACTION_KEYS}
    execs = {k: 0.0 for k in ACTION_KEYS}
    sharpes: list[float] = []
    n_symbols = 0
    n_stance = 0

    for fp in sorted(glob.glob(os.path.join(DATA_CACHE_DIR, "*.csv"))):
        sym = os.path.basename(fp).replace("-EQ.csv", "").replace(".csv", "").strip().upper()
        if sym in INDEX_SYMS:
            continue
        df = pd.read_csv(fp)
        if len(df) < 300 or "Date" not in df.columns or "Close" not in df.columns:
            continue
        df["Date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
        df = df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
        df = df[df["Date"] >= "2014-01-01"].reset_index(drop=True)
        if len(df) < 300:
            continue
        d_w = df.iloc[65:].reset_index(drop=True)
        oos_start = max(0, int(len(d_w) * 0.72) - 60)
        sub = d_w.iloc[oos_start:].reset_index(drop=True)
        if len(sub) < 120:
            continue

        bt = sim.simulate_backtest(sym, sub["Close"].tolist(), df=sub, initial_capital=100000.0)
        for k, v in bt.get("stanceActionDistribution", {}).items():
            stance[k] += float(v)
        if sum(bt.get("stanceActionDistribution", {}).values()) > 0:
            n_stance += 1
        for k, v in bt.get("policyActionDistribution", {}).items():
            policy[k] += float(v)
        if bt["totalTrades"] > 0:
            sharpes.append(bt["sharpeRatio"])
            for k, v in bt["actionDistribution"].items():
                execs[k] += float(v)
        n_symbols += 1

    return stance, policy, execs, sharpes, n_symbols, n_stance


def main() -> int:
    if not os.path.exists(CACHE_PATH):
        print(f"MISSING OOF CACHE: {CACHE_PATH} (run python -m ml_service.tune_and_train first)")
        return 1
    if not os.path.exists(REPORT_PATH):
        print(f"MISSING REPORT: {REPORT_PATH} (run python -m ml_service.tune_and_train first)")
        return 1

    with open(REPORT_PATH, "r", encoding="utf-8") as fh:
        previous = json.load(fh)

    cache = np.load(CACHE_PATH, allow_pickle=True)
    horizons = _horizon_metrics(cache)
    panel = _build_panel(cache)
    tactical = _evaluate_cross_asset_tactical_portfolio(panel, vix_series=panel["vix_norm"], n_trials=12)
    stance, policy, execs, sharpes, n_symbols, n_stance = _eval_symbols()

    stance_pct = _pct(stance)
    max_action = max(stance_pct.values()) if stance_pct else 100.0

    report = {
        **previous,
        "elapsed_secs": previous.get("elapsed_secs"),
        "horizons": horizons,
        "drl_single_asset_oos": {
            "evaluated_symbols": n_symbols,
            "stance_evaluated_symbols": n_stance,
            "mean_symbol_sharpe": round(float(np.mean(sharpes)) if sharpes else 0.0, 4),
            "action_distribution_pct": stance_pct,
            "max_single_action_pct": max_action,
            "policy_argmax_pct": _pct(policy),
            "execution_transition_pct": _pct(execs),
        },
        "drl_oos_portfolio": {
            "evaluated_symbols": n_symbols,
            "action_distribution_pct": stance_pct,
            "max_single_action_pct": max_action,
            "action_distribution_source": "per_bar_policy_stance",
            "policy_argmax_pct": _pct(policy),
            "execution_transition_pct": _pct(execs),
            **tactical,
        },
        "report_rebuilt_from_cache": True,
        "rebuilt_at": datetime.now(timezone.utc).isoformat(),
    }

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    shutil.copy2(REPORT_PATH, os.path.join(CHECKPOINTS_DIR, f"phase1_oos_report.backup_{ts}.json"))
    with open(REPORT_PATH, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)

    print("=== REBUILT PHASE 1 REPORT ===")
    print(json.dumps({
        "horizons": {h: {k: horizons[h][k] for k in (
            "daily_mean_ic", "monthly_icir", "directional_accuracy", "base_rate_up")}
            for h in ("h1", "h5", "h20")},
        "drl_oos_portfolio": report["drl_oos_portfolio"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
