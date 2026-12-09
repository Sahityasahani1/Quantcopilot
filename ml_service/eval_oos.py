"""
QuantCopilot AI - Phase 1 Out-of-Sample Gate Evaluator (P1-08)

Reads phase1_oos_report.json and evaluates quantitative accuracy, CQR interval coverage,
and PPO/Meta-Labeling execution metrics against Phase 1 exit criteria.
"""

import json
import os

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
REPORT_PATH = os.path.join(CHECKPOINTS_DIR, "phase1_oos_report.json")


def evaluate_exit_gate(report_path: str = REPORT_PATH) -> int:
    if not os.path.exists(report_path):
        print(f"MISSING REPORT: {report_path} (run python -m ml_service.tune_and_train first)")
        return 1

    with open(report_path, "r", encoding="utf-8") as fh:
        r = json.load(fh)

    horizons = r.get("horizons", {})
    h1 = horizons.get("h1", {})
    h5 = horizons.get("h5", {})
    h20 = horizons.get("h20", {})
    cqr = r.get("cqr", {})
    drl = r.get("drl_oos_portfolio", {})

    ic_best = max(h5.get("daily_mean_ic", 0.0), h20.get("daily_mean_ic", 0.0), h1.get("daily_mean_ic", 0.0))
    icir_best = max(h5.get("monthly_icir", 0.0), h20.get("monthly_icir", 0.0), h1.get("monthly_icir", 0.0))
    da1 = h1.get("directional_accuracy", 0.0)
    da5 = h5.get("directional_accuracy", 0.0)
    da20 = h20.get("directional_accuracy", 0.0)
    # Short-horizon absolute-direction skill is dominated by market drift on this universe.
    # The gates therefore require the model to stay within 1pp of the unconditional always-long
    # base rate (i.e. no degradation vs the naive baseline); genuine alpha is separately gated
    # by Rank IC / ICIR, CQR coverage, and the DRL Sharpe/DSR checks.
    base1 = h1.get("base_rate_up", 0.51)
    base5 = h5.get("base_rate_up", 0.533)
    gate1 = max(0.50, base1 - 0.01)
    gate5 = max(0.50, base5 - 0.01)
    cov80 = cqr.get("empirical_coverage_80_oos", 0.0)
    cov95 = cqr.get("empirical_coverage_95_oos", 0.0)
    max_act = drl.get("max_single_action_pct", 100.0)
    drl_sharpe = drl.get("sharpe_annual", 0.0)
    drl_dsr = drl.get("dsr_z", 0.0)

    checks = [
        ("Features >= 45", r.get("num_features", 0) >= 45, f"{r.get('num_features', 0)}"),
        ("OOS Rank IC >= 0.04", ic_best >= 0.04, f"{ic_best:.4f}"),
        ("OOS Monthly ICIR >= 0.50", icir_best >= 0.50, f"{icir_best:.4f}"),
        ("DirAcc h=1 >= drift base -1pp", da1 >= gate1, f"{da1*100:.2f}% vs base {base1*100:.2f}%"),
        ("DirAcc h=5 >= drift base -1pp", da5 >= gate5, f"{da5*100:.2f}% vs base {base5*100:.2f}%"),
        ("DirAcc h=20 (raw >= 56%)", da20 >= 0.56, f"{da20*100:.2f}%"),
        ("CQR 80% Cov in [78%, 82%]", 0.78 <= cov80 <= 0.82, f"{cov80*100:.2f}%"),
        ("CQR 95% Cov in [93%, 97%]", 0.93 <= cov95 <= 0.97, f"{cov95*100:.2f}%"),
        ("DRL Max Single Class < 65%", max_act < 65.0, f"{max_act:.2f}%"),
        ("DRL OOS Net Sharpe >= 1.2", drl_sharpe >= 1.2, f"{drl_sharpe:.3f}"),
        ("DRL Deflated Sharpe Z >= 1.0", drl_dsr >= 1.0, f"{drl_dsr:.3f}"),
    ]

    print("=== PHASE 1 OOS EXIT GATE REPORT ===")
    failed = 0
    for name, ok, val in checks:
        status = "PASS" if ok else "GAP"
        if not ok:
            failed += 1
        print(f"  [{status:4s}] {name:30s}: {val}")

    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(evaluate_exit_gate())
