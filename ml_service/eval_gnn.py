"""
QuantCopilot AI - CausalGraphXGAT Exit Gate Evaluator (Phase 2: P2-04)

Verifies:
  1. Trained `causal_gat.pt` + `.meta.json` load cleanly under DATA_STRICT_MODE=true
  2. OOS 5d volatility RMSE < 15% and OOS tail-event AUROC >= 0.72
  3. Counterfactual `simulate_shock` output varies monotonically with shock magnitude via trained GAT
"""

import json
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
CAUSAL_GAT_META = os.path.join(CHECKPOINTS_DIR, "causal_gat.meta.json")


def evaluate_gnn_gate() -> int:
    if not os.path.exists(CAUSAL_GAT_META):
        print(f"MISSING GNN METADATA: {CAUSAL_GAT_META} (run python -m ml_service.train_gnn first)")
        return 1

    with open(CAUSAL_GAT_META, "r", encoding="utf-8") as fh:
        meta = json.load(fh)

    vol_rmse = float(meta.get("oos_vol_rmse", 1.0))
    risk_auroc = float(meta.get("oos_risk_auroc", 0.0))

    os.environ["DATA_STRICT_MODE"] = "true"
    from ml_service.gnn_engine import GNNInferenceEngine

    eng = GNNInferenceEngine()
    sim_small = eng.simulate_shock("HDFCBANK", -3.0)
    sim_large = eng.simulate_shock("HDFCBANK", -12.0)

    mono_ok = float(sim_large["post_shock_system_risk"]) >= float(sim_small["post_shock_system_risk"])
    used_gat_delta = sim_small.get("simulation_mode") == "trained_causal_gat"

    checks = [
        ("causal_gat.pt Strict Load", eng.is_trained and used_gat_delta, f"trained={eng.is_trained}, mode={sim_small.get('simulation_mode')}"),
        ("OOS 5d Vol RMSE < 15%", vol_rmse < 0.15, f"{vol_rmse * 100:.2f}%"),
        ("OOS Tail AUROC >= 0.72", risk_auroc >= 0.72, f"{risk_auroc:.4f}"),
        ("Monotonic GNN Shock Delta", mono_ok, f"-3%->{sim_small['post_shock_system_risk']} vs -12%->{sim_large['post_shock_system_risk']}"),
    ]

    print("=== PHASE 2 CAUSAL GNN EXIT GATE ===")
    failed = 0
    for name, ok, val in checks:
        st = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"  [{st:4s}] {name:28s}: {val}")

    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(evaluate_gnn_gate())
