"""
QuantCopilot AI - Phase 1 Out-of-Sample Gate Evaluator (P1-08)

Reads ``phase1_oos_report.json`` (model OOS metrics) and
``xs_backtest_report.json`` (cost-aware cross-sectional backtest) and evaluates
promotion against *tradeable* evidence rather than the old hard-coded
``h20 DirAcc >= 56%`` rule.

Promotion requires a cost-surviving edge:
  - raw-return and beta-residual rank IC,
  - long-only alpha vs an equal-weight benchmark net of cash costs,
  - sector-neutral long/short net spread after costs (beta-neutral fallback),
  - low CSCV PBO for both the strategy grid and model-selection trials.

Absolute directional accuracy and the vol-normalised target IC are printed as
diagnostics only: over a rising universe they are dominated by the up-rate and
do not measure tradeable alpha.
"""

from __future__ import annotations

import json
import os

from ml_service.validation import evaluate_tradeable_promotion

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "phase1_oos_report.json")
XS_REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "xs_backtest_report.json")


def _load_json(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def evaluate_exit_gate(report_path: str = REPORT_PATH, xs_report_path: str = XS_REPORT_PATH) -> int:
    report = _load_json(report_path)
    if report is None:
        print(f"MISSING REPORT: {report_path} (run python -m ml_service.tune_and_train first)")
        return 1
    xs_report = _load_json(xs_report_path)

    horizons = report.get("horizons", {})
    h1 = horizons.get("h1", {})
    h5 = horizons.get("h5", {})
    h20 = horizons.get("h20", {})
    cqr = report.get("cqr", {})
    drl = report.get("drl_oos_portfolio", {})

    cov80 = cqr.get("empirical_coverage_80_oos", 0.0)
    cov95 = cqr.get("empirical_coverage_95_oos", 0.0)
    max_act = drl.get("max_single_action_pct", 100.0)
    drl_sharpe = drl.get("sharpe_annual", 0.0)
    drl_dsr = drl.get("dsr_z", 0.0)

    # --- Safety / calibration gates (unchanged) -----------------------------
    safety_checks = [
        ("Features >= 45", report.get("num_features", 0) >= 45, f"{report.get('num_features', 0)}"),
        ("CQR 80% Cov in [78%, 82%]", 0.78 <= cov80 <= 0.82, f"{cov80*100:.2f}%"),
        ("CQR 95% Cov in [93%, 97%]", 0.93 <= cov95 <= 0.97, f"{cov95*100:.2f}%"),
        ("DRL Max Single Class < 65%", max_act < 65.0, f"{max_act:.2f}%"),
        ("DRL OOS Net Sharpe >= 1.2", drl_sharpe >= 1.2, f"{drl_sharpe:.3f}"),
        ("DRL Deflated Sharpe Z >= 1.0", drl_dsr >= 1.0, f"{drl_dsr:.3f}"),
    ]

    # --- Tradeable promotion gate (replaces DirAcc h20 >= 56%) --------------
    promotion = evaluate_tradeable_promotion(report, xs_report, horizon="20")

    print("=== QUANTCOPILOT PROMOTION GATE (tradeable evidence) ===")
    print(f"  horizon: h=20   xs_report: {'loaded' if xs_report else 'MISSING'}")
    failed = 0
    for check in promotion["checks"]:
        status = "PASS" if check["ok"] else "GAP"
        if not check["ok"]:
            failed += 1
        print(f"  [{status:4s}] {check['name']:52s}: {check['detail']}")

    print("\n=== SAFETY / CALIBRATION GATES ===")
    for name, ok, val in safety_checks:
        status = "PASS" if ok else "GAP"
        if not ok:
            failed += 1
        print(f"  [{status:4s}] {name:32s}: {val}")

    diag = promotion["diagnostics"]
    print("\n=== DIAGNOSTICS (non-gating) ===")
    print(f"  h20 DirAcc              : {diag['directional_accuracy']*100:.2f}% "
          f"(base {diag['base_rate_up']*100:.2f}%, {diag['excess_vs_base_pp']:+.2f}pp vs base)")
    print(f"  h20 normalised-target IC: {diag['normalised_target_ic']:.4f} (not tradeable)")
    print(f"  h1 / h5 DirAcc          : {h1.get('directional_accuracy',0)*100:.2f}% / "
          f"{h5.get('directional_accuracy',0)*100:.2f}%")
    print(f"  ICIR (h1/h5/h20)        : {h1.get('monthly_icir',0):.3f} / "
          f"{h5.get('monthly_icir',0):.3f} / {h20.get('monthly_icir',0):.3f}")
    print(f"  neutralisation          : {diag['neutralisation_note']}")
    print(f"  sector neutrality       : {diag['sector_neutral_note']}")
    print(f"  L/S metric              : {diag['ls_metric_note']}")
    print(f"  PBO metric              : {diag['pbo_metric_note']}")

    snap = promotion.get("snapshot", {})
    print("\n=== REPORT SNAPSHOT (check for staleness) ===")
    print(f"  xs generated_at         : {snap.get('xs_generated_at')}")
    print(f"  xs cache                : {snap.get('xs_cache')}")
    print(f"  slippage bps/side       : {snap.get('slippage_bps_per_side')}")

    print(f"\nRESULT: {'PROMOTE' if failed == 0 else f'BLOCKED ({failed} failed gates)'}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(evaluate_exit_gate())
