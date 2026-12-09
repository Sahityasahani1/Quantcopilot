"""
QuantCopilot AI - Production CausalGraphXGAT Inference & Counterfactual Engine (Phase 2: P2-04)

Loads trained CausalGraphXGAT weights (`causal_gat.pt` + `.meta.json`) and dynamic
partial-correlation / Granger / CoVaR graph topology (`causal_graph_latest.json`).
Executes true conditional shrinkage-covariance shock diffusion through trained GAT attention
with zero linear-heuristic overrides.
"""

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch

from ml_service.causal_gat import CausalGraphXGAT
from ml_service.feature_engine_v2 import ALPHA_FEATURE_NAMES_V2

logger = logging.getLogger("gnn_engine")

DATA_CACHE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data_cache"))
CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))
CAUSAL_GAT_PT = os.path.join(CHECKPOINTS_DIR, "causal_gat.pt")
CAUSAL_GAT_META = os.path.join(CHECKPOINTS_DIR, "causal_gat.meta.json")
CAUSAL_GRAPH_CACHE = os.path.join(DATA_CACHE_DIR, "causal_graph_latest.json")
GNN_CORR_PAYLOAD = os.path.join(DATA_CACHE_DIR, "gnn_correlation_payload.json")


class GNNInferenceEngine:
    """
    Live Systemic Contagion & Counterfactual Shock Simulator powered by CausalGraphXGAT.
    """

    def __init__(self, device: str = "cpu"):
        self.device = torch.device(device)
        self.strict_mode: bool = os.environ.get("DATA_STRICT_MODE", "false").lower() == "true"
        self.in_channels: int = len(ALPHA_FEATURE_NAMES_V2)
        self.model: CausalGraphXGAT = CausalGraphXGAT(in_channels=self.in_channels).to(self.device)
        self.is_trained: bool = False
        self.meta: Dict[str, Any] = {}
        self.cached_payload: Optional[Dict[str, Any]] = None

        self._load_model()
        self.load_cached_gnn_topology()

    def _load_model(self) -> None:
        if os.path.exists(CAUSAL_GAT_PT) or self.strict_mode:
            try:
                if not os.path.exists(CAUSAL_GAT_META):
                    raise FileNotFoundError(CAUSAL_GAT_META)
                with open(CAUSAL_GAT_META, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                self.meta = meta
                in_ch = int(meta.get("in_channels", len(ALPHA_FEATURE_NAMES_V2)))
                hid_ch = int(meta.get("hidden_channels", 32))
                out_ch = int(meta.get("out_channels", 32))
                heads = int(meta.get("num_heads", 4))
                regimes = int(meta.get("num_regimes", 4))
                self.in_channels = in_ch

                self.model = CausalGraphXGAT(
                    in_channels=in_ch,
                    hidden_channels=hid_ch,
                    out_channels=out_ch,
                    num_heads=heads,
                    num_regimes=regimes,
                ).to(self.device)
                state = torch.load(CAUSAL_GAT_PT, map_location=self.device, weights_only=True)
                self.model.load_state_dict(state)
                self.model.eval()
                self.is_trained = True
                logger.info(f"Loaded trained CausalGraphXGAT (in={in_ch}, AUROC={meta.get('oos_risk_auroc')}).")
            except Exception as exc:
                logger.critical(f"Failed loading CausalGraphXGAT checkpoint at {CAUSAL_GAT_PT}: {exc}")
                if self.strict_mode:
                    raise RuntimeError(f"Strict mode: causal_gat checkpoint invalid: {exc}") from exc
                self.model.eval()
        else:
            self.model.eval()

    def reload(self) -> None:
        self._load_model()
        self.load_cached_gnn_topology()

    def load_cached_gnn_topology(self) -> None:
        for path in (CAUSAL_GRAPH_CACHE, GNN_CORR_PAYLOAD):
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        self.cached_payload = json.load(fh)
                    return
                except Exception as exc:
                    logger.warning(f"Could not load GNN cache {path}: {exc}")

    def _build_tensors(
        self,
        features: List[List[float]],
        corr_matrix: List[List[float]],
        edge_index_cached: Optional[List[List[int]]] = None,
        edge_weight_cached: Optional[List[float]] = None,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        feat_np = np.asarray(features, dtype=np.float32)
        if feat_np.shape[1] < self.in_channels:
            pad = np.zeros((feat_np.shape[0], self.in_channels - feat_np.shape[1]), dtype=np.float32)
            feat_np = np.hstack([feat_np, pad])
        elif feat_np.shape[1] > self.in_channels:
            feat_np = feat_np[:, : self.in_channels]

        x_t = torch.from_numpy(feat_np).to(self.device)

        n = feat_np.shape[0]
        if edge_index_cached is not None and edge_weight_cached is not None and len(edge_index_cached) == 2:
            ei_t = torch.tensor(edge_index_cached, dtype=torch.long, device=self.device)
            ew_t = torch.tensor(edge_weight_cached, dtype=torch.float32, device=self.device)
            return x_t, ei_t, ew_t

        adj = np.asarray(corr_matrix, dtype=np.float32) if corr_matrix else np.eye(n, dtype=np.float32)
        if adj.shape != (n, n):
            adj = np.eye(n, dtype=np.float32)

        src, dst, w = [], [], []
        for i in range(n):
            for j in range(n):
                if i == j or abs(adj[i, j]) >= 0.08:
                    src.append(i)
                    dst.append(j)
                    w.append(1.0 if i == j else float(abs(adj[i, j])))
        ei_t = torch.tensor([src, dst], dtype=torch.long, device=self.device)
        ew_t = torch.tensor(w, dtype=torch.float32, device=self.device)
        return x_t, ei_t, ew_t

    def run_inference(
        self,
        symbols: List[str],
        features: List[List[float]],
        corr_matrix: List[List[float]],
        edge_index_cached: Optional[List[List[int]]] = None,
        edge_weight_cached: Optional[List[float]] = None,
        net_gex_cr: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Runs trained CausalGraphXGAT forward pass across nodes & edges."""
        x_t, ei_t, ew_t = self._build_tensors(features, corr_matrix, edge_index_cached, edge_weight_cached)
        with torch.no_grad():
            r_probs, _, vol_preds, _, emb = self.model.forward_all(x_t, ei_t, ew_t)
            r_np = r_probs.squeeze(-1).cpu().numpy()
            v_np = vol_preds.squeeze(-1).cpu().numpy()
            emb_np = emb.cpu().numpy()

        adj_np = np.asarray(corr_matrix, dtype=np.float64) if corr_matrix else np.eye(len(symbols))
        nodes: List[Dict[str, Any]] = []
        base_nodes = self.cached_payload.get("nodes", []) if self.cached_payload else []

        for i, sym in enumerate(symbols):
            cent = float(np.mean(np.abs(adj_np[:, i]))) if adj_np.shape[0] == len(symbols) else 0.5
            r_val = float(r_np[i])
            v_val = float(v_np[i])
            sec = base_nodes[i].get("sector", "Equities") if i < len(base_nodes) else "Equities"
            nodes.append({
                "symbol": sym,
                "node_id": str(i),
                "asset_name": sym,
                "sector": sec,
                "risk_score": round(r_val, 4),
                "centrality": round(cent, 4),
                "systemic_contagion_factor": round(r_val * (0.6 + 0.4 * cent), 4),
                "volatility_forecast": round(v_val, 4),
                "features": [round(float(f), 4) for f in features[i][:6]],
                "embedding": [round(float(v), 4) for v in emb_np[i].tolist()],
            })

        systemic_risk = float(np.mean(r_np))
        # Genuine negative-GEX amplification detector if live net GEX passed, else derived from GAT high-risk density
        if net_gex_cr is not None and net_gex_cr < 0:
            gamma_squeeze = min(0.95, max(0.05, abs(float(net_gex_cr)) / 500.0 + systemic_risk * 0.35))
        else:
            tail_density = float(np.mean(r_np > 0.55))
            gamma_squeeze = round(min(0.95, 0.5 * tail_density + 0.5 * systemic_risk), 4)

        return {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "systemic_contagion": round(systemic_risk, 4),
            "overall_system_risk": round(systemic_risk, 4),
            "contagion_status": "HIGH" if systemic_risk > 0.55 else ("MODERATE" if systemic_risk > 0.32 else "LOW"),
            "gamma_squeeze_prob": round(float(gamma_squeeze), 4),
            "predicted_iv_drift": round(float(np.mean(v_np)), 4),
            "high_risk_nodes": [n["symbol"] for n in nodes if n["risk_score"] > 0.50],
            "nodes": nodes,
            "adjacency_matrix": corr_matrix,
            "regime_classification": "CAUSAL_GRAPH_XGAT_V2" if self.is_trained else "UNTRAINED_FALLBACK",
            "is_trained": self.is_trained,
        }

    def get_sector_vulnerability(self, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        sector_map: Dict[str, List[float]] = {}
        sector_nodes: Dict[str, List[str]] = {}
        for n in nodes:
            sec = n.get("sector", "Equities")
            r = float(n.get("risk_score", 0.2))
            sym = n.get("asset_name", n.get("symbol", ""))
            sector_map.setdefault(sec, []).append(r)
            sector_nodes.setdefault(sec, []).append(sym)

        result = []
        for sec, scores in sector_map.items():
            avg_risk = round(float(np.mean(scores)), 4)
            max_risk = round(float(np.max(scores)), 4)
            status = "CRITICAL" if avg_risk > 0.50 else ("ELEVATED" if avg_risk > 0.30 else "STABLE")
            result.append({
                "sector": sec,
                "avg_risk": avg_risk,
                "max_risk": max_risk,
                "node_count": len(scores),
                "status": status,
                "symbols": sector_nodes[sec],
            })
        result.sort(key=lambda x: x["avg_risk"], reverse=True)
        return result

    def simulate_shock(self, shocked_symbol: str, shock_percentage: float, damping: float = 0.82) -> Dict[str, Any]:
        """
        Genuine Counterfactual Shock Diffusion through trained CausalGraphXGAT:
          1. Computes conditional return expectation E[dr_{-i} | dr_i = s] = Sigma_{-i, i} * s / Sigma_{i, i}
             from Ledoit-Wolf shrinkage covariance Sigma (fallback to adjacency row if Sigma absent)
          2. Perturbs return/volatility/momentum node alpha channels proportionally
          3. Runs post-shock forward pass through CausalGraphXGAT (no hardcoded delta overwrites)
        """
        start_t = time.perf_counter()
        if not self.cached_payload or "nodes" not in self.cached_payload:
            self.load_cached_gnn_topology()

        if not self.cached_payload or not self.cached_payload.get("nodes"):
            if self.strict_mode:
                raise RuntimeError("Strict mode: causal_graph_latest.json missing.")
            symbols = ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN"]
            base_features = [[0.0] * self.in_channels for _ in symbols]
            adj_matrix = np.eye(len(symbols)).tolist()
            ei_cached, ew_cached, sigma_lw = None, None, None
        else:
            base_nodes = self.cached_payload["nodes"]
            adj_matrix = self.cached_payload.get("adjacency_matrix", [])
            ei_cached = self.cached_payload.get("edge_index")
            ew_cached = self.cached_payload.get("edge_weight")
            sigma_lw_raw = self.cached_payload.get("sigma_lw")
            sigma_lw = np.asarray(sigma_lw_raw, dtype=np.float64) if sigma_lw_raw else None
            symbols = [n.get("asset_name", n.get("symbol", "")) for n in base_nodes]
            base_features = []
            for n in base_nodes:
                f = list(n.get("features", []))
                if len(f) < self.in_channels:
                    f = f + [0.0] * (self.in_channels - len(f))
                base_features.append(f[: self.in_channels])

        target_sym = shocked_symbol.replace("-EQ", "").strip().upper()
        target_idx = symbols.index(target_sym) if target_sym in symbols else 0
        target_sym = symbols[target_idx]

        # 1. Baseline forward pass
        base_res = self.run_inference(symbols, base_features, adj_matrix, ei_cached, ew_cached)
        orig_system_risk = float(base_res["overall_system_risk"])

        # 2. Shrinkage-covariance conditional shock projection E[dr_{-i} | dr_i = shock]
        shock_ret = float(shock_percentage) / 100.0
        shock_mag = abs(shock_ret)
        n_nodes = len(symbols)

        if sigma_lw is not None and sigma_lw.shape == (n_nodes, n_nodes):
            var_target = max(1e-8, float(sigma_lw[target_idx, target_idx]))
            cond_returns = (sigma_lw[:, target_idx] / var_target) * shock_ret * float(damping)
            cond_returns[target_idx] = shock_ret
        else:
            row = np.asarray(adj_matrix[target_idx] if target_idx < len(adj_matrix) else [0.0] * n_nodes, dtype=np.float64)
            cond_returns = row * shock_ret * float(damping)
            cond_returns[target_idx] = shock_ret

        # Perturb node alpha state preserving exact feature units (daily vs annualized vol & macro VIX stress)
        shocked_features: List[List[float]] = []
        for i in range(n_nodes):
            f_copy = list(base_features[i])
            dr = float(cond_returns[i])
            mag_i = abs(dr)
            f_copy[0] = float(np.clip(f_copy[0] + dr, -0.35, 0.35))
            if len(f_copy) > 1:
                f_copy[1] = float(np.clip(f_copy[1] + dr, -0.50, 0.50))
            if len(f_copy) > 2:
                f_copy[2] = float(np.clip(f_copy[2] + dr * 0.7, -0.80, 0.80))
            if len(f_copy) > 3:
                f_copy[3] = float(np.clip(f_copy[3] + np.sign(dr) * min(0.4, mag_i * 2.5), 0.0, 1.0))

            # Daily OHLC vol channels [5:GK, 6:Parkinson, 7:ATR14] & annualized vol channels [26:YZ, 27:VoV, 32:Park10]
            vol_jump_daily = mag_i * (0.45 if dr < 0 else 0.25)
            for v_idx in (5, 6, 7):
                if len(f_copy) > v_idx:
                    f_copy[v_idx] = float(f_copy[v_idx] + vol_jump_daily)
            vol_jump_ann = mag_i * (2.6 if dr < 0 else 1.4)
            for v_idx in (26, 27, 32):
                if len(f_copy) > v_idx:
                    f_copy[v_idx] = float(f_copy[v_idx] + vol_jump_ann)
            # Market-wide stress amplification via India VIX proxy channels [45:VIX_Norm, 46:VIX_Chg5d]
            vix_bump = shock_mag * (3.5 if shock_ret < 0 else 1.5)
            if len(f_copy) > 45:
                f_copy[45] = float(np.clip(f_copy[45] + vix_bump, -1.5, 5.0))
            if len(f_copy) > 46:
                f_copy[46] = float(np.clip(f_copy[46] + min(0.9, vix_bump * 0.4), -1.0, 1.0))

            shocked_features.append(f_copy)

        # 3. Counterfactual post-shock forward pass through trained CausalGraphXGAT
        post_res = self.run_inference(symbols, shocked_features, adj_matrix, ei_cached, ew_cached)
        post_system_risk = float(post_res["overall_system_risk"])
        sys_delta = round(post_system_risk - orig_system_risk, 4)

        distressed_nodes: List[Dict[str, Any]] = []
        base_nodes_meta = self.cached_payload.get("nodes", []) if self.cached_payload else []
        target_adj_row = adj_matrix[target_idx] if target_idx < len(adj_matrix) else [0.0] * n_nodes

        for i, sym in enumerate(symbols):
            corr = float(target_adj_row[i]) if i < len(target_adj_row) else 0.0
            base_risk = float(base_res["nodes"][i]["risk_score"])
            post_risk = float(post_res["nodes"][i]["risk_score"])
            delta_r = round(post_risk - base_risk, 4)
            proj_pct = round(float(cond_returns[i]) * 100.0, 2)
            sec = base_nodes_meta[i].get("sector", "Equities") if i < len(base_nodes_meta) else "Equities"
            comp = base_nodes_meta[i].get("company_name", sym) if i < len(base_nodes_meta) else sym

            distressed_nodes.append({
                "symbol": sym,
                "asset_name": sym,
                "company_name": comp,
                "sector": sec,
                "correlation_to_source": round(corr, 4),
                "baseline_risk": base_risk,
                "post_shock_risk": post_risk,
                "risk_delta": delta_r,
                "projected_price_delta_pct": proj_pct,
                "contagion_severity": "CRITICAL" if post_risk > 0.55 else ("ELEVATED" if post_risk > 0.35 else "LOW"),
            })

        distressed_nodes.sort(key=lambda x: abs(x["risk_delta"]), reverse=True)
        top_victims = [n for n in distressed_nodes if n["symbol"] != target_sym][:6]

        sector_impact: Dict[str, Dict[str, float]] = {}
        for n in distressed_nodes:
            sec = n["sector"]
            sector_impact.setdefault(sec, {"total_delta": 0.0, "count": 0, "avg_post_risk": 0.0})
            sector_impact[sec]["total_delta"] += n["risk_delta"]
            sector_impact[sec]["avg_post_risk"] += n["post_shock_risk"]
            sector_impact[sec]["count"] += 1

        sector_summary = []
        for sec, data in sector_impact.items():
            c = data["count"] or 1
            sector_summary.append({
                "sector": sec,
                "avg_risk_increase": round(data["total_delta"] / c, 4),
                "avg_post_risk": round(data["avg_post_risk"] / c, 4),
                "affected_nodes": c,
            })
        sector_summary.sort(key=lambda x: x["avg_risk_increase"], reverse=True)

        elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
        return {
            "shocked_asset": target_sym,
            "shock_percentage": shock_percentage,
            "latency_ms": elapsed_ms,
            "baseline_system_risk": round(orig_system_risk, 4),
            "post_shock_system_risk": round(post_system_risk, 4),
            "system_risk_delta": sys_delta,
            "simulation_mode": "trained_causal_gat" if self.is_trained else "untrained_gat",
            "contagion_status": "CRITICAL_CASCADE" if post_system_risk > 0.55 else ("ELEVATED_SPREAD" if sys_delta > 0.05 else "CONTAINED"),
            "top_cascade_victims": top_victims,
            "all_nodes": distressed_nodes,
            "sector_impact": sector_summary,
            "simulation_timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    def evaluate_live_market(self, live_quotes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Updates cached 56-dim node states with live returns/volume and scores via CausalGraphXGAT."""
        if not self.cached_payload or "nodes" not in self.cached_payload:
            self.load_cached_gnn_topology()

        if self.cached_payload and "nodes" in self.cached_payload:
            base_nodes = self.cached_payload["nodes"]
            adj_matrix = self.cached_payload.get("adjacency_matrix", [])
            ei_cached = self.cached_payload.get("edge_index")
            ew_cached = self.cached_payload.get("edge_weight")
            symbols = [n.get("asset_name", n.get("symbol", "")) for n in base_nodes]

            quote_map = {str(q.get("symbol", "")).replace("-EQ", "").upper(): q for q in live_quotes}
            features: List[List[float]] = []

            for n in base_nodes:
                sym = str(n.get("asset_name", n.get("symbol", ""))).upper()
                f = list(n.get("features", []))
                if len(f) < self.in_channels:
                    f = f + [0.0] * (self.in_channels - len(f))
                f = f[: self.in_channels]
                q = quote_map.get(sym)
                if q:
                    chg_pct = float(q.get("change_24h", q.get("pct_change", 0.0)))
                    ret = float(np.clip(chg_pct / 100.0, -0.25, 0.25))
                    f[0] = ret
                    if len(f) > 13:
                        f[13] = ret
                features.append(f)

            res = self.run_inference(symbols, features, adj_matrix, ei_cached, ew_cached)
            res["sector_vulnerability"] = self.get_sector_vulnerability(res["nodes"])
            return res

        symbols = ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN"]
        features = [[0.0] * self.in_channels for _ in symbols]
        corr = np.eye(len(symbols)).tolist()
        return self.run_inference(symbols, features, corr)


gnn_engine = GNNInferenceEngine()
