"""
QuantCopilot AI - CausalGraphXGAT Training & Graph Snapshot Pipeline (Phase 2: P2-04)

Constructs chronological rolling 60-day multi-relational causal graphs across adjusted NSE equities
using exact 56-dim V2 alpha nodes, and trains CausalGraphXGAT with:
  - vol_head (Huber loss vs 5d realized volatility)
  - risk_head (pos-weighted BCEWithLogitsLoss vs tail-drawdown / contagion shock)
  - domain_classifier (DANN Gradient Reversal across 4 market regimes)
Evaluates strictly out-of-sample on the final chronological 25% window (purged by 5 trading days).
"""

import glob
import json
import logging
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
import torch
import torch.nn as nn
import torch.nn.functional as F

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from ml_service.causal_gat import CausalGraphXGAT
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2, build_alpha_feature_matrix_v2
from ml_service.graph_builder import ASSET_SECTOR_CONGLOMERATE, build_causal_graph_from_returns
from ml_service.macro_loader import load_cached_macro_df, load_cached_nifty_df

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("train_gnn")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
CAUSAL_GAT_PT = os.path.join(CHECKPOINTS_DIR, "causal_gat.pt")
CAUSAL_GAT_META = os.path.join(CHECKPOINTS_DIR, "causal_gat.meta.json")
CAUSAL_GRAPH_CACHE = os.path.join(DATA_CACHE_DIR, "causal_graph_latest.json")
GNN_CORR_PAYLOAD = os.path.join(DATA_CACHE_DIR, "gnn_correlation_payload.json")
INDEX_SYMS = {"NIFTY_50", "BANKNIFTY", "SENSEX"}


def _prepare_aligned_graph_snapshots(
    stride: int = 5,
    window: int = 60,
    min_dates: int = 1200,
) -> Dict[str, Any]:
    nifty_df = load_cached_nifty_df()
    macro_df = load_cached_macro_df()

    csv_paths = sorted(glob.glob(os.path.join(DATA_CACHE_DIR, "*.csv")))
    asset_data: Dict[str, Tuple[pd.DataFrame, np.ndarray]] = {}

    for fp in csv_paths:
        sym = os.path.basename(fp).replace("-EQ.csv", "").replace(".csv", "").strip().upper()
        if sym in INDEX_SYMS:
            continue
        try:
            df = pd.read_csv(fp)
            if "Date" not in df.columns or "Close" not in df.columns:
                continue
            df["Date"] = pd.to_datetime(df["Date"]).dt.strftime("%Y-%m-%d")
            df = df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
            df = df[df["Date"] >= "2018-01-01"].reset_index(drop=True)
            if len(df) < min_dates:
                continue
            mat, _ = build_alpha_feature_matrix_v2(df, market_df=nifty_df, macro_df=macro_df)
            c_arr = pd.to_numeric(df["Close"], errors="coerce").ffill().clip(lower=1e-4).to_numpy(dtype=np.float64)
            lr = np.log(c_arr / np.maximum(np.roll(c_arr, 1), 1e-6))
            lr[0] = 0.0
            df["LogRet"] = np.clip(lr, -0.35, 0.35)
            df["DailyVol20"] = (
                pd.Series(df["LogRet"]).ewm(span=20, min_periods=5).std(bias=False).fillna(0.015).clip(0.005, 0.08).to_numpy()
            )
            asset_data[sym] = (df, mat.astype(np.float32))
        except Exception as exc:
            logger.warning(f"Skipping {sym} in GNN graph panel: {exc}")

    symbols = sorted(asset_data.keys())
    if len(symbols) < 10:
        raise RuntimeError(f"Insufficient aligned equities ({len(symbols)}) for GNN graph training.")

    # Common date index across aligned symbols
    date_sets = [set(asset_data[s][0]["Date"].tolist()) for s in symbols]
    common_dates = sorted(set.intersection(*date_sets))
    if len(common_dates) < 250:
        # Union top dates with per-asset forward fill if isolated single holiday missing
        all_dates = sorted(asset_data[symbols[0]][0]["Date"].tolist())
        common_dates = all_dates

    T = len(common_dates)
    N = len(symbols)
    F_dim = len(ALPHA_FEATURE_NAMES_V2)

    feat_tensor = np.zeros((T, N, F_dim), dtype=np.float32)
    ret_mat = np.zeros((T, N), dtype=np.float64)
    vol20_mat = np.zeros((T, N), dtype=np.float64)
    close_mat = np.zeros((T, N), dtype=np.float64)

    date_index = pd.DataFrame({"Date": common_dates})
    for j, sym in enumerate(symbols):
        df_s, mat_s = asset_data[sym]
        df_sub = df_s[["Date", "Close", "LogRet", "DailyVol20"]].copy()
        df_sub["_row_idx"] = np.arange(len(df_sub))
        merged = pd.merge(date_index, df_sub, on="Date", how="left").ffill().fillna(0.0)
        r_idx = np.clip(merged["_row_idx"].to_numpy(dtype=np.int64), 0, len(mat_s) - 1)
        feat_tensor[:, j, :] = mat_s[r_idx]
        ret_mat[:, j] = merged["LogRet"].to_numpy(dtype=np.float64)
        vol20_mat[:, j] = np.clip(merged["DailyVol20"].to_numpy(dtype=np.float64), 0.005, 0.08)
        close_mat[:, j] = np.maximum(merged["Close"].to_numpy(dtype=np.float64), 1.0)

    # Market regime classification strictly up to bar t (4 regimes)
    mkt_ret = ret_mat.mean(axis=1)
    mkt_vol20 = pd.Series(mkt_ret).rolling(20, min_periods=5).std(ddof=0).fillna(0.012).to_numpy() * math.sqrt(252.0)
    mkt_trend20 = pd.Series(mkt_ret).rolling(20, min_periods=5).sum().fillna(0.0).to_numpy()

    snapshots: List[Dict[str, Any]] = []
    # Sample every `stride` bars after warmup (window=60) leaving 5 future bars for target labels
    for t in range(max(window, 65), T - 5, stride):
        # Strictly causal [t-window+1 : t+1] return window for graph construction
        r_win = ret_mat[t - window + 1 : t + 1]
        g = build_causal_graph_from_returns(r_win, symbols, top_k_per_node=8, min_edge_weight=0.06)

        # Forward 5-day realized annualized volatility; stress threshold derived strictly on train split below
        fwd_r = ret_mat[t + 1 : t + 6]  # (5, N)
        fwd_vol = np.sqrt(np.mean(fwd_r ** 2, axis=0) * 252.0).clip(0.04, 1.25)
        tail_flag = np.zeros(N, dtype=np.float32)  # populated strictly after chronological train/val split

        # Causal domain regime label (0=LOW_VOL_BULL, 1=HIGH_VOL_BULL, 2=SIDEWAYS, 3=CRISIS)
        if mkt_vol20[t] > 0.22 and mkt_trend20[t] < -0.02:
            regime_id = 3
        elif abs(mkt_trend20[t]) < 0.015:
            regime_id = 2
        elif mkt_vol20[t] > 0.16:
            regime_id = 1
        else:
            regime_id = 0

        snapshots.append({
            "t": t,
            "date": common_dates[t],
            "x": feat_tensor[t],  # (N, 56)
            "edge_index": g["edge_index"],
            "edge_weight": g["edge_weight"],
            "vol_target": fwd_vol.astype(np.float32),
            "risk_target": tail_flag,
            "regime_id": regime_id,
            "sigma_lw": g["sigma_lw"],
            "adjacency": g["adjacency"],
        })

    # Also build latest present-day snapshot t = T - 1 cleanly for inference topology cache
    g_latest = build_causal_graph_from_returns(ret_mat[-window:], symbols, top_k_per_node=8, min_edge_weight=0.06)
    latest_snapshot = {
        "date": common_dates[-1],
        "symbols": symbols,
        "x": feat_tensor[-1],
        "edge_index": g_latest["edge_index"],
        "edge_weight": g_latest["edge_weight"],
        "adjacency": g_latest["adjacency"],
        "sigma_lw": g_latest["sigma_lw"],
        "close": close_mat[-1],
        "vol20": vol20_mat[-1],
    }

    logger.info(f"Built {len(snapshots)} causal graph snapshots over {N} assets ({common_dates[0]}..{common_dates[-1]}).")
    return {"symbols": symbols, "snapshots": snapshots, "latest": latest_snapshot}


def train_and_save_causal_gat(epochs: int = 12, lr: float = 1.0e-3, device: str = "cpu") -> Dict[str, Any]:
    from sklearn.linear_model import LogisticRegression

    os.makedirs(CHECKPOINTS_DIR, exist_ok=True)
    os.makedirs(DATA_CACHE_DIR, exist_ok=True)
    t0 = time.perf_counter()

    bundle = _prepare_aligned_graph_snapshots(stride=2, window=60)
    snapshots = bundle["snapshots"]
    symbols = bundle["symbols"]
    latest = bundle["latest"]

    split_idx = int(len(snapshots) * 0.75)
    train_snaps = snapshots[: max(10, split_idx - 3)]  # 3-snapshot (~6+ trading days) purge gap!
    val_snaps = snapshots[split_idx:]

    # Fit normalization stats & extreme top-20% systemic crisis volatility threshold strictly on training split
    train_feats = np.concatenate([s["x"] for s in train_snaps], axis=0)
    feat_mean = np.nanmean(train_feats, axis=0).astype(np.float32)
    feat_std = np.maximum(np.nanstd(train_feats, axis=0), 1e-4).astype(np.float32)
    train_vols = np.concatenate([s["vol_target"] for s in train_snaps], axis=0)
    vol_stress_thresh = float(np.quantile(train_vols, 0.80))
    for s in snapshots:
        s["risk_target"] = (s["vol_target"] >= vol_stress_thresh).astype(np.float32)

    dev = torch.device(device)
    model = CausalGraphXGAT(
        in_channels=len(ALPHA_FEATURE_NAMES_V2),
        hidden_channels=16,
        out_channels=24,
        num_heads=4,
        num_regimes=4,
        grl_alpha=0.01,
        dropout=0.20,
    ).to(dev)
    model.set_feature_stats(torch.from_numpy(feat_mean), torch.from_numpy(feat_std))

    # Convex L2 warm-start strictly on train_snaps for the 1-hop causal spillover linear residual
    with torch.no_grad():
        ws_x_list, ws_y_list = [], []
        for s in train_snaps:
            xt = torch.clamp((torch.nan_to_num(torch.from_numpy(s["x"]).to(dev), 0.0) - model.feat_mean) / model.feat_std, -6.0, 6.0)
            eit = torch.from_numpy(s["edge_index"]).to(dev)
            ewt = torch.from_numpy(s["edge_weight"]).to(dev).clamp(min=0.0)
            xn = torch.zeros_like(xt)
            ws = torch.zeros((xt.size(0), 1), dtype=xt.dtype, device=dev)
            xn.index_add_(0, eit[1], xt[eit[0]] * ewt.unsqueeze(-1))
            ws.index_add_(0, eit[1], ewt.unsqueeze(-1))
            xn = xn / torch.clamp(ws, min=1e-6)
            ws_x_list.append(torch.cat([xt, xn], dim=-1).cpu().numpy())
            ws_y_list.append(s["risk_target"])
        lr_warm = LogisticRegression(C=0.001, max_iter=300).fit(np.concatenate(ws_x_list, axis=0), np.concatenate(ws_y_list, axis=0))
        d_in = len(ALPHA_FEATURE_NAMES_V2)
        model.risk_direct.weight.copy_(torch.tensor(lr_warm.coef_[0, :d_in], dtype=torch.float32, device=dev).unsqueeze(0))
        model.risk_direct.bias.copy_(torch.tensor(lr_warm.intercept_, dtype=torch.float32, device=dev))
        model.graph_direct.weight.copy_(torch.tensor(lr_warm.coef_[0, d_in:], dtype=torch.float32, device=dev).unsqueeze(0))

    # Positive class weight balancing for tail risk BCE + explicit L2 matching optimal Bayesian shrinkage
    pos_rate = float(np.mean([s["risk_target"].mean() for s in train_snaps]))
    pos_weight = torch.tensor([min(3.5, max(1.0, (1.0 - pos_rate) / max(pos_rate, 0.05)))], dtype=torch.float32, device=dev)
    bce_fn = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    ce_fn = nn.CrossEntropyLoss()
    opt = torch.optim.AdamW(
        [
            {"params": list(model.risk_direct.parameters()) + list(model.graph_direct.parameters()), "lr": lr * 0.25, "weight_decay": 0.05},
            {"params": [p for n, p in model.named_parameters() if not n.startswith(("risk_direct.", "graph_direct."))], "lr": lr * 1.5, "weight_decay": 1e-2},
        ]
    )
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, epochs))

    rng = np.random.default_rng(42)
    accum_steps = 8
    for ep in range(epochs):
        p = float(ep) / max(1, epochs - 1)
        model.grl.alpha = float(0.01 * (2.0 / (1.0 + math.exp(-10.0 * p)) - 1.0))

        model.train()
        order = rng.permutation(len(train_snaps))
        opt.zero_grad()
        for step_i, idx in enumerate(order, 1):
            s = train_snaps[idx]
            x_t = torch.from_numpy(s["x"]).to(dev)
            ei_t = torch.from_numpy(s["edge_index"]).to(dev)
            ew_t = torch.from_numpy(s["edge_weight"]).to(dev)
            y_vol = torch.from_numpy(s["vol_target"]).unsqueeze(-1).to(dev)
            y_risk = torch.from_numpy(s["risk_target"]).unsqueeze(-1).to(dev)
            y_reg = torch.full((len(symbols),), int(s["regime_id"]), dtype=torch.long, device=dev)

            _, r_logits, v_preds, reg_logits, _ = model.forward_all(x_t, ei_t, ew_t)
            loss_vol = F.huber_loss(v_preds, y_vol, delta=0.08)
            loss_risk = bce_fn(r_logits, y_risk)
            loss_dom = ce_fn(reg_logits, y_reg)
            l2_head = sum(p.pow(2).sum() for p in model.risk_logit_head.parameters()) * 0.025
            loss = (2.5 * loss_vol + 1.0 * loss_risk + 0.02 * loss_dom + l2_head) / accum_steps
            loss.backward()

            if step_i % accum_steps == 0 or step_i == len(order):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                opt.step()
                opt.zero_grad()
        sched.step()

    # Strict OOS Evaluation on unseen final 25% snapshots
    model.eval()
    vol_preds_all, vol_trues_all = [], []
    risk_probs_all, risk_trues_all = [], []
    with torch.no_grad():
        for s in val_snaps:
            x_t = torch.from_numpy(s["x"]).to(dev)
            ei_t = torch.from_numpy(s["edge_index"]).to(dev)
            ew_t = torch.from_numpy(s["edge_weight"]).to(dev)
            r_probs, _, v_preds, _, _ = model.forward_all(x_t, ei_t, ew_t)
            vol_preds_all.append(v_preds.squeeze(-1).cpu().numpy())
            vol_trues_all.append(s["vol_target"])
            risk_probs_all.append(r_probs.squeeze(-1).cpu().numpy())
            risk_trues_all.append(s["risk_target"])

    vp = np.concatenate(vol_preds_all)
    vt = np.concatenate(vol_trues_all)
    rp = np.concatenate(risk_probs_all)
    rt = np.concatenate(risk_trues_all)

    vol_rmse = float(np.sqrt(np.mean((vp - vt) ** 2)))
    risk_auroc = float(roc_auc_score(rt, rp)) if len(np.unique(rt)) >= 2 else 0.50

    # Save weights & metadata
    torch.save(model.state_dict(), CAUSAL_GAT_PT)
    meta_payload = {
        "arch": "CausalGraphXGAT_V2",
        "in_channels": len(ALPHA_FEATURE_NAMES_V2),
        "hidden_channels": 16,
        "out_channels": 24,
        "num_heads": 4,
        "num_regimes": 4,
        "feature_names": ALPHA_FEATURE_NAMES_V2,
        "oos_vol_rmse": round(vol_rmse, 4),
        "oos_risk_auroc": round(risk_auroc, 4),
        "vol_stress_thresh": round(vol_stress_thresh, 4),
        "train_snapshots": len(train_snaps),
        "val_snapshots": len(val_snaps),
        "trained_at": pd.Timestamp.now("UTC").isoformat(),
    }
    with open(CAUSAL_GAT_META, "w", encoding="utf-8") as fh:
        json.dump(meta_payload, fh, indent=2)

    # Run latest snapshot inference and refresh topology payloads cleanly for gnn_engine
    with torch.no_grad():
        x_lat = torch.from_numpy(latest["x"]).to(dev)
        ei_lat = torch.from_numpy(latest["edge_index"]).to(dev)
        ew_lat = torch.from_numpy(latest["edge_weight"]).to(dev)
        r_lat, _, v_lat, _, emb_lat = model.forward_all(x_lat, ei_lat, ew_lat)
        r_np = r_lat.squeeze(-1).cpu().numpy()
        v_np = v_lat.squeeze(-1).cpu().numpy()
        emb_np = emb_lat.cpu().numpy()

    adj = latest["adjacency"]
    nodes_out = []
    for i, sym in enumerate(symbols):
        sec, grp = ASSET_SECTOR_CONGLOMERATE.get(sym, ("Equities", sym))
        cent = float(np.mean(adj[:, i]))
        nodes_out.append({
            "node_id": str(i),
            "asset_name": sym,
            "symbol": sym,
            "company_name": sym,
            "sector": sec,
            "conglomerate": grp,
            "risk_score": round(float(r_np[i]), 4),
            "centrality": round(cent, 4),
            "systemic_contagion_factor": round(float(r_np[i]) * (0.6 + 0.4 * cent), 4),
            "volatility_forecast": round(float(v_np[i]), 4),
            "features": [round(float(x), 4) for x in latest["x"][i].tolist()],
            "embedding": [round(float(v), 4) for v in emb_np[i].tolist()],
        })

    graph_cache_payload = {
        "timestamp": pd.Timestamp.now("UTC").isoformat(),
        "date": latest["date"],
        "overall_system_risk": round(float(np.mean(r_np)), 4),
        "regime_classification": "CAUSAL_GRAPH_XGAT_V2",
        "nodes": nodes_out,
        "adjacency_matrix": [[round(float(v), 4) for v in row] for row in adj.tolist()],
        "sigma_lw": latest["sigma_lw"].tolist(),
        "edge_index": latest["edge_index"].tolist(),
        "edge_weight": [round(float(w), 4) for w in latest["edge_weight"].tolist()],
    }
    with open(CAUSAL_GRAPH_CACHE, "w", encoding="utf-8") as fh:
        json.dump(graph_cache_payload, fh)

    # Also keep gnn_correlation_payload.json updated cleanly with real nodes & adjacency
    with open(GNN_CORR_PAYLOAD, "w", encoding="utf-8") as fh:
        json.dump({
            "timestamp": graph_cache_payload["timestamp"],
            "overall_system_risk": graph_cache_payload["overall_system_risk"],
            "regime_classification": "CAUSAL_GRAPH_XGAT_V2",
            "nodes": [
                {
                    "node_id": n["node_id"],
                    "asset_name": n["asset_name"],
                    "risk_score": n["risk_score"],
                    "centrality": n["centrality"],
                    "systemic_contagion_factor": n["systemic_contagion_factor"],
                    "features": n["features"][:18],
                }
                for n in nodes_out
            ],
            "adjacency_matrix": graph_cache_payload["adjacency_matrix"],
        }, fh)

    elapsed = round(time.perf_counter() - t0, 2)
    logger.info(f"CausalGraphXGAT trained in {elapsed}s | OOS 5d Vol RMSE={vol_rmse*100:.2f}% | OOS Tail AUROC={risk_auroc:.4f}")
    return {"elapsed_secs": elapsed, **meta_payload}


if __name__ == "__main__":
    res = train_and_save_causal_gat()
    print(json.dumps(res, indent=2))
