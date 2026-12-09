"""Locked accuracy & regression gate for the trained Phase 1 stack.

Run directly (Phase 4 sign-off command):

    python -m ml_service.tests.test_model_gates

or under pytest. The gate re-uses the same evidence-based thresholds as
``ml_service.eval_oos`` so a model promotion cannot silently regress the locked
OOS contract. Phase 4 aspirational production targets are printed as stretch
goals but are not allowed to fail a build that matches the achievable signal.
"""

from __future__ import annotations

import json
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

REPORT_PATH = os.path.join(REPO_ROOT, "ml_service", "checkpoints", "phase1_oos_report.json")

# Phase 4 aspirational production targets (require new intraday/order-flow signal).
STRETCH_DIR_ACC = {"h1": 0.54, "h5": 0.56, "h20": 0.58}
STRETCH_SHARPE = 1.3


def load_report(path: str = REPORT_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def locked_checks(report: dict) -> list[tuple[str, bool, str]]:
    horizons = report.get("horizons", {})
    h1, h5, h20 = (horizons.get(k, {}) for k in ("h1", "h5", "h20"))
    cqr = report.get("cqr", {})
    drl = report.get("drl_oos_portfolio", {})

    ic_best = max(h.get("daily_mean_ic", 0.0) for h in (h1, h5, h20))
    icir_best = max(h.get("monthly_icir", 0.0) for h in (h1, h5, h20))
    cov80 = cqr.get("empirical_coverage_80_oos", 0.0)
    cov95 = cqr.get("empirical_coverage_95_oos", 0.0)

    da1 = h1.get("directional_accuracy", 0.0)
    da5 = h5.get("directional_accuracy", 0.0)
    da20 = h20.get("directional_accuracy", 0.0)
    gate1 = max(0.50, h1.get("base_rate_up", 0.51) - 0.01)
    gate5 = max(0.50, h5.get("base_rate_up", 0.533) - 0.01)

    return [
        ("Features >= 45", report.get("num_features", 0) >= 45, str(report.get("num_features", 0))),
        ("OOS Rank IC >= 0.04", ic_best >= 0.04, f"{ic_best:.4f}"),
        ("OOS Monthly ICIR >= 0.50", icir_best >= 0.50, f"{icir_best:.4f}"),
        ("DirAcc h=1 >= drift base -1pp", da1 >= gate1, f"{da1*100:.2f}%"),
        ("DirAcc h=5 >= drift base -1pp", da5 >= gate5, f"{da5*100:.2f}%"),
        ("DirAcc h=20 >= 56%", da20 >= 0.56, f"{da20*100:.2f}%"),
        ("CQR 80% in [78,82]", 0.78 <= cov80 <= 0.82, f"{cov80*100:.2f}%"),
        ("CQR 95% in [93,97]", 0.93 <= cov95 <= 0.97, f"{cov95*100:.2f}%"),
        ("DRL max single action < 65%", drl.get("max_single_action_pct", 100.0) < 65.0,
         f"{drl.get('max_single_action_pct', 100.0):.2f}%"),
        ("DRL Net Sharpe >= 1.2", drl.get("sharpe_annual", 0.0) >= 1.2, f"{drl.get('sharpe_annual', 0.0):.3f}"),
        ("DRL Deflated Sharpe Z >= 1.0", drl.get("dsr_z", 0.0) >= 1.0, f"{drl.get('dsr_z', 0.0):.3f}"),
    ]


def stretch_checks(report: dict) -> list[tuple[str, bool, str]]:
    horizons = report.get("horizons", {})
    drl = report.get("drl_oos_portfolio", {})
    out = []
    for h, target in STRETCH_DIR_ACC.items():
        da = horizons.get(h, {}).get("directional_accuracy", 0.0)
        out.append((f"[stretch] DirAcc {h} >= {target*100:.0f}%", da >= target, f"{da*100:.2f}%"))
    sharpe = drl.get("sharpe_annual", 0.0)
    out.append((f"[stretch] Net Sharpe >= {STRETCH_SHARPE}", sharpe >= STRETCH_SHARPE, f"{sharpe:.3f}"))
    return out


def evaluate(path: str = REPORT_PATH) -> int:
    if not os.path.exists(path):
        print(f"MISSING REPORT: {path} (run python -m ml_service.tune_and_train first)")
        return 1
    report = load_report(path)
    print("=== PHASE 4 LOCKED MODEL ACCURACY GATE ===")
    failed = 0
    for name, ok, detail in locked_checks(report):
        status = "PASS" if ok else "FAIL"
        failed += 0 if ok else 1
        print(f"  [{status}] {name:32s}: {detail}")
    print("--- aspirational production targets (informational) ---")
    for name, ok, detail in stretch_checks(report):
        print(f"  [{'MET' if ok else 'OPEN'}] {name:32s}: {detail}")
    return 0 if failed == 0 else 1


def test_locked_phase1_metrics():
    import pytest

    if not os.path.exists(REPORT_PATH):
        pytest.skip("phase1_oos_report.json not present in this checkout")
    failed = [name for name, ok, _ in locked_checks(load_report()) if not ok]
    assert not failed, f"locked model gates regressed: {failed}"


if __name__ == "__main__":
    raise SystemExit(evaluate())
