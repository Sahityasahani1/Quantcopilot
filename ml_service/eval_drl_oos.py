"""Refresh PPO and tactical OOS risk metrics from saved 644-asset artifacts.

This avoids rerunning Optuna and model fitting when only the execution guard or
portfolio drawdown control changes.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict

import numpy as np
import pandas as pd

from ml_service.drl_policy import DRLExecutionSimulator
from ml_service.tune_and_train import (
    CHECKPOINTS_DIR,
    REPORT_PATH,
    _evaluate_cross_asset_tactical_portfolio,
    load_panel_universe,
)


def _pct(counts: Dict[str, float]) -> Dict[str, float]:
    total = max(1.0, sum(counts.values()))
    return {key: round(value * 100.0 / total, 2) for key, value in counts.items()}


def _tactical_panel(cache_path: str) -> pd.DataFrame:
    cache = np.load(cache_path, allow_pickle=True)
    d1 = pd.DataFrame({
        "Date": cache["h1_dates"].astype(str),
        "Symbol": cache["h1_syms"].astype(str),
        "p1": cache["h1_q50"],
        "raw_ret_h1": cache["h1_y_raw"],
        "vix_norm": cache["vix_norm"],
        "sigma_t": cache["meta_sigma"],
    })
    d5 = pd.DataFrame({
        "Date": cache["h5_dates"].astype(str),
        "Symbol": cache["h5_syms"].astype(str),
        "p5": cache["h5_q50"],
    })
    d20 = pd.DataFrame({
        "Date": cache["h20_dates"].astype(str),
        "Symbol": cache["h20_syms"].astype(str),
        "p20": cache["h20_q50"],
    })
    return d20.merge(d5, on=["Date", "Symbol"]).merge(d1, on=["Date", "Symbol"])


def evaluate(
    report_path: str = REPORT_PATH,
    cache_path: str | None = None,
    panel: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    cache_path = cache_path or os.path.join(CHECKPOINTS_DIR, "oof_cache.npz")
    panel = panel or load_panel_universe(min_rows=300)
    simulator = DRLExecutionSimulator()
    execution_counts = {"BUY_LONG": 0.0, "SELL_SHORT": 0.0, "HOLD_WAIT": 0.0, "HEDGE_REDUCE": 0.0}
    policy_counts = dict(execution_counts)
    stance_counts = dict(execution_counts)
    symbol_sharpes: list[float] = []
    symbol_drawdowns: list[float] = []
    evaluated = policy_evaluated = stance_evaluated = 0

    for symbol, (frame, _, _) in sorted(panel["sym_frames"].items()):
        start = max(0, int(len(frame) * 0.72) - 60)
        oos = frame.iloc[start:].reset_index(drop=True)
        if len(oos) < 120:
            continue
        result = simulator.simulate_backtest(
            symbol, oos["Close"].tolist(), df=oos, initial_capital=100_000.0
        )
        symbol_drawdowns.append(float(result.get("maxDrawdownPct", 0.0)))
        for key, value in result.get("stanceActionDistribution", {}).items():
            stance_counts[key] = stance_counts.get(key, 0.0) + float(value)
        for key, value in result.get("policyActionDistribution", {}).items():
            policy_counts[key] = policy_counts.get(key, 0.0) + float(value)
        if sum(result.get("stanceActionDistribution", {}).values()) > 0:
            stance_evaluated += 1
        if sum(result.get("policyActionDistribution", {}).values()) > 0:
            policy_evaluated += 1
        if result.get("totalTrades", 0) > 0:
            symbol_sharpes.append(float(result.get("sharpeRatio", 0.0)))
            for key, value in result.get("actionDistribution", {}).items():
                execution_counts[key] = execution_counts.get(key, 0.0) + float(value)
            evaluated += 1

    stance_pct = _pct(stance_counts)
    policy_pct = _pct(policy_counts)
    execution_pct = _pct(execution_counts)
    max_action = max(stance_pct.values()) if stance_pct else 100.0

    tactical_panel = _tactical_panel(cache_path)
    tactical = _evaluate_cross_asset_tactical_portfolio(
        tactical_panel, tactical_panel["vix_norm"], n_trials=12
    )
    tactical_long_only = _evaluate_cross_asset_tactical_portfolio(
        tactical_panel, tactical_panel["vix_norm"], n_trials=12, long_only=True
    )

    with open(report_path, "r", encoding="utf-8") as handle:
        report = json.load(handle)
    report["drl_single_asset_oos"] = {
        "evaluated_symbols": evaluated,
        "policy_evaluated_symbols": policy_evaluated,
        "stance_evaluated_symbols": stance_evaluated,
        "mean_symbol_sharpe": round(float(np.mean(symbol_sharpes)) if symbol_sharpes else 0.0, 4),
        "mean_symbol_max_drawdown_pct": round(float(np.mean(symbol_drawdowns)) if symbol_drawdowns else 0.0, 2),
        "worst_symbol_max_drawdown_pct": round(float(np.max(symbol_drawdowns)) if symbol_drawdowns else 0.0, 2),
        "action_distribution_pct": stance_pct,
        "max_single_action_pct": max_action,
        "policy_argmax_pct": policy_pct,
        "execution_transition_pct": execution_pct,
    }
    report["drl_oos_portfolio"] = {
        "evaluated_symbols": len(panel["sym_frames"]),
        "action_distribution_pct": stance_pct,
        "max_single_action_pct": max_action,
        "action_distribution_source": "per_bar_policy_stance",
        "policy_argmax_pct": policy_pct,
        "execution_transition_pct": execution_pct,
        **tactical,
    }
    report["drl_oos_portfolio_long_only"] = {
        "note": "Cash-equity shorting is not implementable for retail in India; quote this number.",
        **tactical_long_only,
    }
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, allow_nan=False)
    return report


if __name__ == "__main__":
    result = evaluate()
    print(json.dumps({
        "drl_oos_portfolio": result["drl_oos_portfolio"],
        "drl_single_asset_oos": result["drl_single_asset_oos"],
    }, indent=2, allow_nan=False))
