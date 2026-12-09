"""Export trained PyTorch checkpoints to ONNX and verify < 1e-4 numerical parity (Phase 4 P4-01)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Tuple

import numpy as np
import onnxruntime as ort
import torch
import torch.nn as nn
import torch.nn.functional as F

from ml_service.causal_gat import CausalGraphXGAT
from ml_service.deep_forecaster import TemporalAttentionForecaster
from ml_service.drl_policy import DeepRLTradingAgent

CHECKPOINTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "checkpoints"))


def build_dense_gat_inputs(
    num_nodes: int,
    edge_index: np.ndarray,
    edge_weight: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Convert sparse (edge_index, edge_weight) into dense [dst, src] weight/mask matrices."""
    raw_weight = np.zeros((num_nodes, num_nodes), dtype=np.float32)
    raw_mask = np.zeros((num_nodes, num_nodes), dtype=np.float32)
    src = edge_index[0]
    dst = edge_index[1]
    raw_weight[dst, src] = edge_weight.astype(np.float32)
    raw_mask[dst, src] = 1.0
    return raw_weight, raw_mask


class _DenseGATConv(nn.Module):
    """ONNX-safe dense matrix equivalent of torch_geometric.nn.GATConv(edge_dim=1, add_self_loops=True, fill_value='mean')."""

    def __init__(self, gat_layer: Any) -> None:
        super().__init__()
        self.heads = int(gat_layer.heads)
        self.out_channels = int(gat_layer.out_channels)
        self.concat = bool(gat_layer.concat)
        self.negative_slope = float(gat_layer.negative_slope)

        self.register_buffer("lin_weight", gat_layer.lin.weight.detach().clone())
        self.register_buffer("lin_edge_weight", gat_layer.lin_edge.weight.detach().clone())
        self.register_buffer("att_src", gat_layer.att_src.detach().clone())
        self.register_buffer("att_dst", gat_layer.att_dst.detach().clone())
        self.register_buffer("att_edge", gat_layer.att_edge.detach().clone())
        self.register_buffer("bias", gat_layer.bias.detach().clone())

    def forward(self, x: torch.Tensor, gat_weight: torch.Tensor, gat_mask: torch.Tensor) -> torch.Tensor:
        n_nodes = x.size(0)
        z = F.linear(x, self.lin_weight).view(n_nodes, self.heads, self.out_channels)  # (N, H, C)

        alpha_src = (z * self.att_src).sum(dim=-1)  # (N, H)
        alpha_dst = (z * self.att_dst).sum(dim=-1)  # (N, H)

        # gat_weight is [dst, src]; lin_edge transforms scalar edge attr -> (N, N, H, C)
        e_emb = F.linear(gat_weight.unsqueeze(-1), self.lin_edge_weight).view(
            n_nodes, n_nodes, self.heads, self.out_channels
        )
        alpha_edge = (e_emb * self.att_edge.unsqueeze(0)).sum(dim=-1)  # (N_dst, N_src, H)

        logits = alpha_dst.unsqueeze(1) + alpha_src.unsqueeze(0) + alpha_edge
        logits = F.leaky_relu(logits, negative_slope=self.negative_slope)
        masked_logits = logits + (1.0 - gat_mask.unsqueeze(-1)) * (-1e9)
        attn = F.softmax(masked_logits, dim=1)  # normalized across src for each dst

        # out[dst, h, c] = sum_src attn[dst, src, h] * z[src, h, c]
        out = torch.einsum("djh,jhc->dhc", attn, z)
        if self.concat:
            return out.reshape(n_nodes, self.heads * self.out_channels) + self.bias
        return out.mean(dim=1) + self.bias


class _DenseCausalGATWrapper(nn.Module):
    """Exact ONNX-exportable equivalent of CausalGraphXGAT using dense adjacency matrices."""

    def __init__(self, model: CausalGraphXGAT) -> None:
        super().__init__()
        self.register_buffer("feat_mean", model.feat_mean.detach().clone())
        self.register_buffer("feat_std", model.feat_std.detach().clone())
        self.dense_gat1 = _DenseGATConv(model.gat1)
        self.norm1 = model.norm1
        self.dense_gat2 = _DenseGATConv(model.gat2)
        self.skip_proj = model.skip_proj
        self.risk_direct = model.risk_direct
        self.graph_direct = model.graph_direct
        self.vol_head = model.vol_head
        self.risk_logit_head = model.risk_logit_head

    def forward(self, x: torch.Tensor, raw_weight: torch.Tensor, raw_mask: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        n_nodes = x.size(0)
        x_clean = torch.nan_to_num(x, nan=0.0, posinf=5.0, neginf=-5.0)
        x_in = torch.clamp((x_clean - self.feat_mean) / self.feat_std, -6.0, 6.0)

        # 1-hop neighbor aggregation without adding extra self-loops (matches forward_all)
        w_pos = torch.clamp(raw_weight, min=0.0) * raw_mask
        w_sum = torch.clamp(w_pos.sum(dim=1, keepdim=True), min=1e-6)
        x_neigh = torch.matmul(w_pos, x_in) / w_sum

        # PyG GATConv(add_self_loops=True, fill_value="mean") replaces/adds self-loops with edge mean
        eye = torch.eye(n_nodes, dtype=x.dtype, device=x.device)
        gat_mask = torch.clamp(raw_mask + eye, max=1.0)
        mean_attr = (raw_weight * raw_mask).sum() / torch.clamp(raw_mask.sum(), min=1.0)
        non_diag = 1.0 - eye
        gat_weight = raw_weight * non_diag + eye * mean_attr

        h1 = F.elu(self.norm1(self.dense_gat1(x_in, gat_weight, gat_mask)))
        h_graph = F.elu(self.dense_gat2(h1, gat_weight, gat_mask))
        h_skip = F.elu(self.skip_proj(x_in))
        emb = torch.cat([h_graph, h_skip], dim=-1)

        vol_preds = F.softplus(self.vol_head(emb)) + 0.02
        risk_logits = (
            self.risk_direct(x_in)
            + self.graph_direct(x_neigh)
            + self.risk_logit_head(torch.cat([emb, vol_preds], dim=-1))
        )
        risk_probs = torch.sigmoid(risk_logits)
        return risk_probs, risk_logits, vol_preds


def _export_and_verify(
    name: str,
    module: nn.Module,
    args: Tuple[torch.Tensor, ...],
    input_names: list[str],
    output_names: list[str],
    dynamic_axes: Dict[str, Dict[int, str]],
    onnx_path: str,
    reference_outputs: Tuple[torch.Tensor, ...] | None = None,
    tolerance: float = 1e-4,
) -> Dict[str, Any]:
    module.eval()
    with torch.no_grad():
        torch_out = reference_outputs if reference_outputs is not None else module(*args)
    if not isinstance(torch_out, tuple):
        torch_out = (torch_out,)

    torch.onnx.export(
        module,
        args,
        onnx_path,
        input_names=input_names,
        output_names=output_names,
        dynamic_axes=dynamic_axes,
        opset_version=17,
        do_constant_folding=True,
        dynamo=False,
    )

    session = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    ort_inputs = {k: v.detach().cpu().numpy() for k, v in zip(input_names, args)}
    ort_out = session.run(output_names, ort_inputs)

    max_diff = 0.0
    for t_arr, o_arr in zip(torch_out, ort_out):
        diff = float(np.max(np.abs(t_arr.detach().cpu().numpy() - o_arr)))
        max_diff = max(max_diff, diff)

    passed = bool(max_diff < tolerance)
    if not passed:
        raise RuntimeError(f"ONNX parity check failed for {name}: max_abs_diff={max_diff:.6g} >= {tolerance}")

    return {
        "name": name,
        "onnx_file": os.path.basename(onnx_path),
        "bytes": int(os.path.getsize(onnx_path)),
        "max_abs_diff": max_diff,
        "parity_ok": passed,
    }


def export_all_onnx(checkpoints_dir: str = CHECKPOINTS_DIR) -> Dict[str, Any]:
    torch.manual_seed(42)
    results = []

    # 1. TemporalAttentionForecaster
    tf_ckpt = os.path.join(checkpoints_dir, "temporal_forecaster.pt")
    if os.path.exists(tf_ckpt):
        state = torch.load(tf_ckpt, map_location="cpu", weights_only=True)
        input_dim = int(state["revin.gamma"].shape[-1])
        tf_model = TemporalAttentionForecaster(input_dim=input_dim, horizon=20)
        tf_model.load_state_dict(state)
        dummy_tf = (torch.randn(1, 60, input_dim, dtype=torch.float32),)
        results.append(
            _export_and_verify(
                "temporal_forecaster",
                tf_model,
                dummy_tf,
                ["x"],
                ["quantiles", "trend_logits", "temporal_attn", "feat_imp"],
                {"x": {0: "batch"}, "quantiles": {0: "batch"}, "trend_logits": {0: "batch"}, "temporal_attn": {0: "batch"}, "feat_imp": {0: "batch"}},
                os.path.join(checkpoints_dir, "temporal_forecaster.onnx"),
            )
        )

    # 2. DeepRLTradingAgent
    drl_ckpt = os.path.join(checkpoints_dir, "drl_agent.pt")
    if os.path.exists(drl_ckpt):
        state = torch.load(drl_ckpt, map_location="cpu", weights_only=True)
        state_dim = int(state["trunk.0.weight"].shape[1])
        hidden_dim = int(state["trunk.0.weight"].shape[0])
        drl_model = DeepRLTradingAgent(state_dim=state_dim, hidden_dim=hidden_dim)
        drl_model.load_state_dict(state)
        dummy_drl = (torch.randn(2, state_dim, dtype=torch.float32),)
        results.append(
            _export_and_verify(
                "drl_agent",
                drl_model,
                dummy_drl,
                ["state"],
                ["probs", "value", "logits", "mu"],
                {"state": {0: "batch"}, "probs": {0: "batch"}, "value": {0: "batch"}, "logits": {0: "batch"}, "mu": {0: "batch"}},
                os.path.join(checkpoints_dir, "drl_agent.onnx"),
            )
        )

    # 3. CausalGraphXGAT (dense ONNX export verified strictly against PyG forward_all)
    gat_ckpt = os.path.join(checkpoints_dir, "causal_gat.pt")
    if os.path.exists(gat_ckpt):
        state = torch.load(gat_ckpt, map_location="cpu", weights_only=True)
        in_channels = int(state["feat_mean"].shape[-1])
        gat_model = CausalGraphXGAT(in_channels=in_channels)
        gat_model.load_state_dict(state)
        gat_model.eval()
        dummy_x = torch.randn(8, in_channels, dtype=torch.float32)
        src = [i for i in range(8) for j in range(8) if i != j]
        dst = [j for i in range(8) for j in range(8) if i != j]
        dummy_edge_index = torch.tensor([src, dst], dtype=torch.long)
        dummy_edge_weight = torch.rand(len(src), dtype=torch.float32) * 0.5 + 0.1
        with torch.no_grad():
            ref_probs, ref_logits, ref_vol, _, _ = gat_model.forward_all(dummy_x, dummy_edge_index, dummy_edge_weight)
        raw_w_np, raw_m_np = build_dense_gat_inputs(8, dummy_edge_index.numpy(), dummy_edge_weight.numpy())
        results.append(
            _export_and_verify(
                "causal_gat",
                _DenseCausalGATWrapper(gat_model),
                (dummy_x, torch.from_numpy(raw_w_np), torch.from_numpy(raw_m_np)),
                ["x", "raw_weight", "raw_mask"],
                ["risk_probs", "risk_logits", "vol_preds"],
                {
                    "x": {0: "nodes"},
                    "raw_weight": {0: "nodes", 1: "nodes"},
                    "raw_mask": {0: "nodes", 1: "nodes"},
                    "risk_probs": {0: "nodes"},
                    "risk_logits": {0: "nodes"},
                    "vol_preds": {0: "nodes"},
                },
                os.path.join(checkpoints_dir, "causal_gat.onnx"),
                reference_outputs=(ref_probs, ref_logits, ref_vol),
            )
        )

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": results,
    }
    report_path = os.path.join(checkpoints_dir, "onnx_parity_report.json")
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return report


if __name__ == "__main__":
    summary = export_all_onnx()
    print(json.dumps(summary, indent=2))
