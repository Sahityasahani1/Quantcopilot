"""Locked accuracy & regression gate for the trained Phase 1 stack.

Run directly (Phase 4 sign-off command):

    python -m ml_service.tests.test_model_gates

or under pytest. ``locked_checks`` protects the calibration/regression contract
(features, CQR coverage, DRL behaviour, no directional degradation vs the
unconditional up-rate). The old absolute ``h20 DirAcc >= 56%`` rule has been
removed: it is dominated by the universe's up-rate and is retained only as a
diagnostic.

Tradeable promotion (raw-return IC, net long-only alpha, net long/short spread,
PBO) is evaluated by ``ml_service.validation.evaluate_tradeable_promotion`` and
exercised below with synthetic edge / no-edge reports.
"""

from __future__ import annotations

import json
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from ml_service.validation import evaluate_tradeable_promotion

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
    gate20 = max(0.50, h20.get("base_rate_up", 0.5543) - 0.01)

    return [
        ("Features >= 45", report.get("num_features", 0) >= 45, str(report.get("num_features", 0))),
        ("OOS Rank IC >= 0.04", ic_best >= 0.04, f"{ic_best:.4f}"),
        ("OOS Monthly ICIR >= 0.50", icir_best >= 0.50, f"{icir_best:.4f}"),
        ("DirAcc h=1 >= drift base -1pp", da1 >= gate1, f"{da1*100:.2f}%"),
        ("DirAcc h=5 >= drift base -1pp", da5 >= gate5, f"{da5*100:.2f}%"),
        ("DirAcc h=20 >= drift base -1pp", da20 >= gate20, f"{da20*100:.2f}%"),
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


def test_no_absolute_dir_acc_gate_is_locked():
    """The old hard-coded h20 DirAcc 56% rule must not return."""
    report = load_report() if os.path.exists(REPORT_PATH) else None
    if report is None:
        import pytest

        pytest.skip("phase1_oos_report.json not present in this checkout")
    names = [name for name, _, _ in locked_checks(report)]
    assert not any("56%" in name or ">= 56" in name for name in names)


def _edge_reports() -> tuple[dict, dict]:
    report = {
        "horizons": {
            "20": {
                "directional_accuracy": 0.56,
                "base_rate_up": 0.55,
                "daily_mean_ic": 0.05,
            }
        },
        "pbo": {"pbo": 0.20},
    }
    xs = {
        "neutralisation": "cross-sectional demean + optional beta-neutral signal",
        "horizons": {
            "20": {
                "signal_diagnostics": {
                    "mean_ic_raw_return": 0.03,
                    "mean_ic_beta_residual": 0.04,
                },
                "long_only": {"alpha_beta": {"alpha_ann_pct": 3.0, "alpha_tstat": 2.5}},
                "long_short_beta_neutral": {"metrics": {"cagr_pct": 4.0, "t_stat": 2.5}},
            }
        },
        "pbo": {"20": {"pbo": 0.20}},
    }
    return report, xs


def test_tradeable_gate_promotes_evidence_of_edge():
    report, xs = _edge_reports()
    result = evaluate_tradeable_promotion(report, xs, horizon="20")
    assert result["passed"], result["failed"]
    assert result["failed"] == []


def test_tradeable_gate_blocks_no_edge():
    report, xs = _edge_reports()
    diag = xs["horizons"]["20"]["signal_diagnostics"]
    diag["mean_ic_raw_return"] = 0.0099
    diag["mean_ic_beta_residual"] = 0.0415
    xs["horizons"]["20"]["long_only"]["alpha_beta"] = {"alpha_ann_pct": -0.63, "alpha_tstat": -0.24}
    xs["horizons"]["20"]["long_short_beta_neutral"]["metrics"] = {"cagr_pct": -3.09, "t_stat": -0.61}
    xs["pbo"]["20"]["pbo"] = 0.80
    report["pbo"]["pbo"] = 0.99

    result = evaluate_tradeable_promotion(report, xs, horizon="20")
    assert not result["passed"]
    joined = " ".join(result["failed"])
    assert "Raw-return Rank IC" in joined
    assert "Long-only alpha vs EW" in joined
    assert "L/S net alpha" in joined
    assert "PBO" in joined


def test_ls_gate_prefers_hedged_alpha_over_cagr():
    """L/S must be judged on beta-hedged alpha, not raw CAGR or mean t-stat."""
    report, xs = _edge_reports()
    # Negative CAGR with a weak ordinary t-stat, but a positive hedged alpha.
    xs["horizons"]["20"]["long_short_beta_neutral"] = {
        "metrics": {"cagr_pct": -1.0, "t_stat": 0.2},
        "alpha_beta": {"alpha_ann_pct": 3.0, "alpha_tstat": 2.4},
    }
    result = evaluate_tradeable_promotion(report, xs, horizon="20")
    ls_checks = [c for c in result["checks"] if "L/S net alpha" in c["name"]]
    assert len(ls_checks) == 2
    assert all(c["ok"] for c in ls_checks), ls_checks
    assert "+3.00%/yr" in ls_checks[0]["detail"]


def test_model_pbo_is_labelled_threshold_rule_sensitivity():
    report, xs = _edge_reports()
    result = evaluate_tradeable_promotion(report, xs, horizon="20")
    names = [c["name"] for c in result["checks"]]
    assert any("Threshold-rule sensitivity PBO" in n for n in names)
    assert not any("Model-selection PBO" in n for n in names)
    assert "threshold-rule sensitivity" in result["diagnostics"]["pbo_metric_note"]


def test_snapshot_exposes_cache_and_timestamp():
    report, xs = _edge_reports()
    xs["generated_at"] = "2026-12-10T08:17:06Z"
    xs["cache"] = "ml_service/checkpoints/oof_cache.npz"
    result = evaluate_tradeable_promotion(report, xs, horizon="20")
    snap = result["snapshot"]
    assert snap["xs_generated_at"] == "2026-12-10T08:17:06Z"
    assert snap["xs_cache"].endswith("oof_cache.npz")


def test_tradeable_gate_fails_closed_without_xs_report():
    report, _ = _edge_reports()
    result = evaluate_tradeable_promotion(report, None, horizon="20")
    assert not result["passed"]
    assert any("missing" in c["detail"] for c in result["checks"])


if __name__ == "__main__":
    raise SystemExit(evaluate())
