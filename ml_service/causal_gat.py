"""
QuantCopilot AI - Causal Adversarial Multi-Task Graph Attention Network (Phase 2: P2-04)

Upgrades CausalGraphXGAT with:
  1. Training-split channel-wise standardization buffers (`feat_mean`, `feat_std`) preserving
     true cross-node volatility magnitude (avoiding row-wise LayerNorm erasure)
  2. Edge-conditioned GATConv attention (`edge_dim=1`) consuming Ledoit-Wolf partial correlations,
     Granger lead-lag weights, CoVaR tail exceedances, and corporate group links
  3. Magnitude-preserving feature skip concatenated cleanly with 2-hop graph spillover embeddings
  4. Dual supervised targets:
       - vol_head: 5-day forward annualized volatility forecast (Huber loss)
       - risk_head: High-stress forward volatility regime probability (BCEWithLogitsLoss)
  5. Gradient Reversal Domain Classifier enforcing cycle invariance across market regimes
"""

from typing import Optional, Tuple
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch import Tensor
from torch_geometric.nn import GATConv


class GradientReversalFunction(torch.autograd.Function):
    @staticmethod
    def forward(ctx, x: Tensor, alpha: float) -> Tensor:
        ctx.alpha = float(alpha)
        return x.view_as(x)

    @staticmethod
    def backward(ctx, grad_output: Tensor) -> Tuple[Tensor, None]:
        return grad_output.neg() * ctx.alpha, None


class GradientReversalLayer(nn.Module):
    def __init__(self, alpha: float = 0.02) -> None:
        super().__init__()
        self.alpha: float = float(alpha)

    def forward(self, x: Tensor) -> Tensor:
        return GradientReversalFunction.apply(x, self.alpha)


class CausalGraphXGAT(nn.Module):
    def __init__(
        self,
        in_channels: int = 56,
        hidden_channels: int = 16,
        out_channels: int = 24,
        num_heads: int = 4,
        num_regimes: int = 4,
        grl_alpha: float = 0.01,
        dropout: float = 0.25,
    ) -> None:
        super().__init__()
        self.in_channels = int(in_channels)
        self.hidden_channels = int(hidden_channels)
        self.out_channels = int(out_channels)
        self.num_heads = int(num_heads)
        self.dropout_rate = float(dropout)

        self.register_buffer("feat_mean", torch.zeros(1, in_channels, dtype=torch.float32))
        self.register_buffer("feat_std", torch.ones(1, in_channels, dtype=torch.float32))

        self.gat1 = GATConv(
            in_channels=in_channels,
            out_channels=hidden_channels,
            heads=num_heads,
            concat=True,
            edge_dim=1,
            dropout=0.05,
        )
        self.norm1 = nn.LayerNorm(hidden_channels * num_heads)

        self.gat2 = GATConv(
            in_channels=hidden_channels * num_heads,
            out_channels=out_channels,
            heads=2,
            concat=False,
            edge_dim=1,
            dropout=0.05,
        )

        # Magnitude-preserving residual projections (self + 1-hop weighted neighbor spillover)
        self.skip_proj = nn.Linear(in_channels, out_channels)
        self.risk_direct = nn.Linear(in_channels, 1)
        self.graph_direct = nn.Linear(in_channels, 1, bias=False)
        fused_dim = out_channels * 2

        self.grl = GradientReversalLayer(alpha=grl_alpha)
        self.domain_classifier = nn.Sequential(
            nn.Linear(out_channels, hidden_channels),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_channels, num_regimes),
        )

        self.vol_head = nn.Sequential(
            nn.Linear(fused_dim, 24),
            nn.GELU(),
            nn.Dropout(dropout * 0.5),
            nn.Linear(24, 1),
        )
        self.risk_logit_head = nn.Sequential(
            nn.Linear(fused_dim + 1, 24),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(24, 1),
        )

    def set_feature_stats(self, mean: torch.Tensor, std: torch.Tensor) -> None:
        self.feat_mean.copy_(mean.view(1, -1).to(dtype=torch.float32, device=self.feat_mean.device))
        self.feat_std.copy_(torch.clamp(std.view(1, -1), min=1e-4).to(dtype=torch.float32, device=self.feat_std.device))

    def forward_all(
        self,
        x: Tensor,
        edge_index: Tensor,
        edge_weight: Optional[Tensor] = None,
    ) -> Tuple[Tensor, Tensor, Tensor, Tensor, Tensor]:
        """Returns (risk_probs, risk_logits, vol_preds, regime_logits, node_embeddings)."""
        x_clean = torch.nan_to_num(x, nan=0.0, posinf=5.0, neginf=-5.0)
        x_in = torch.clamp((x_clean - self.feat_mean) / self.feat_std, -6.0, 6.0)

        if edge_weight is None:
            e_attr = torch.ones((edge_index.size(1), 1), dtype=x.dtype, device=x.device)
        else:
            e_attr = edge_weight.view(-1, 1).to(dtype=x.dtype, device=x.device)

        # 1-hop normalized weighted neighbor aggregation for causal spillover skip
        n_nodes = x_in.size(0)
        src_idx, dst_idx = edge_index[0], edge_index[1]
        w_flat = e_attr.squeeze(-1).clamp(min=0.0)
        x_neigh = torch.zeros_like(x_in)
        w_sum = torch.zeros((n_nodes, 1), dtype=x_in.dtype, device=x_in.device)
        x_neigh.index_add_(0, dst_idx, x_in[src_idx] * w_flat.unsqueeze(-1))
        w_sum.index_add_(0, dst_idx, w_flat.unsqueeze(-1))
        x_neigh = x_neigh / torch.clamp(w_sum, min=1e-6)

        h1 = F.elu(self.norm1(self.gat1(x_in, edge_index, edge_attr=e_attr)))
        h1 = F.dropout(h1, p=self.dropout_rate, training=self.training)

        h_graph = F.elu(self.gat2(h1, edge_index, edge_attr=e_attr))
        regime_logits = self.domain_classifier(self.grl(h_graph))

        h_skip = F.elu(self.skip_proj(x_in))
        emb = torch.cat([h_graph, h_skip], dim=-1)

        vol_preds = F.softplus(self.vol_head(emb)) + 0.02
        risk_logits = (
            self.risk_direct(x_in)
            + self.graph_direct(x_neigh)
            + self.risk_logit_head(torch.cat([emb, vol_preds], dim=-1))
        )
        risk_probs = torch.sigmoid(risk_logits)

        return risk_probs, risk_logits, vol_preds, regime_logits, emb

    def forward(
        self,
        x: Tensor,
        edge_index: Tensor,
        edge_weight: Optional[Tensor] = None,
    ) -> Tuple[Tensor, Tensor, Tensor]:
        risk_probs, _, _, regime_logits, emb = self.forward_all(x, edge_index, edge_weight=edge_weight)
        return risk_probs, regime_logits, emb
