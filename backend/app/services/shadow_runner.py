"""Multi-week live shadow-trading runner & backtest parity reconciler."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np


@dataclass
class ShadowParityConfig:
    max_impl_shortfall_bps: float = 15.0
    max_weight_te_pct: float = 3.0
    min_rolling_20d_corr: float = 0.95
    max_psi: float = 0.20
    min_consecutive_days: int = 20


@dataclass
class ShadowParityService:
    """Tracks daily EOD signal snapshots, next-open paper fills, and backtest parity."""

    config: ShadowParityConfig = field(default_factory=ShadowParityConfig)
    snapshots: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    parity_log: List[Dict[str, Any]] = field(default_factory=list)

    def record_eod_signals(
        self,
        trade_date: str,
        signals: Sequence[Dict[str, Any]],
        model_version: str = "v2",
    ) -> str:
        """Persist immutable post-close target portfolio weights for next-open execution."""
        run_id = f"SHD-{trade_date}-{uuid.uuid4().hex[:8]}"
        rows: List[Dict[str, Any]] = []
        for row in signals:
            rows.append({
                "run_id": run_id,
                "trade_date": str(trade_date),
                "symbol": str(row["symbol"]).upper(),
                "target_weight": float(row["target_weight"]),
                "pred_q50": float(row.get("pred_q50", 0.0)),
                "cqr_lo80": float(row.get("cqr_lo80", 0.0)),
                "cqr_hi80": float(row.get("cqr_hi80", 0.0)),
                "model_version": model_version,
            })
        self.snapshots[str(trade_date)] = rows
        return run_id

    def execute_next_open_orders(
        self,
        signal_date: str,
        live_quotes: Dict[str, Dict[str, float]],
        current_positions: Dict[str, float],
        order_service: Any,
        account: Dict[str, Any],
        actor_id: str = "shadow_runner",
        aum_inr: float = 1e7,
        halted_symbols: Optional[set[str]] = None,
        session_open: Optional[bool] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Translate target weights from signal_date into next-open OMS paper orders."""
        rows = self.snapshots.get(str(signal_date), [])
        halted = {s.upper() for s in (halted_symbols or set())}
        executed: List[Dict[str, Any]] = []
        missed = 0

        for idx, row in enumerate(rows):
            sym = row["symbol"]
            quote = live_quotes.get(sym)
            if sym in halted or not quote or float(quote.get("ltp", 0.0)) <= 0:
                if abs(row["target_weight"]) > 1e-6:
                    missed += 1
                continue

            ltp = float(quote["ltp"])
            spread_pct = float(quote.get("spread_pct", 0.0005))
            target_shares = int(round((row["target_weight"] * aum_inr) / ltp))
            cur_shares = int(round(current_positions.get(sym, 0.0)))
            delta = target_shares - cur_shares
            if delta == 0:
                continue

            side = "BUY" if delta > 0 else "SELL"
            qty = abs(delta)
            payload = {
                "client_order_id": f"shd-{signal_date}-{sym}-{idx}",
                "symbol": sym,
                "exchange": "NSE",
                "side": side,
                "order_type": "MARKET",
                "product_type": "DELIVERY" if row["target_weight"] >= 0 else "OPTIONS_NRML",
                "qty": float(qty),
                "ltp": ltp,
                "spread_pct": spread_pct,
                "daily_volume": float(quote.get("daily_volume", 1e8)),
                "price_band_pct": float(quote.get("price_band_pct", 20.0)),
                "reference_price": ltp,
            }
            order = order_service.place_order(
                account=account,
                payload=payload,
                actor_id=actor_id,
                session_open=session_open,
            )
            executed.append(order)
        return executed, missed

    def reconcile_daily_parity(
        self,
        trade_date: str,
        live_nav: float,
        bt_nav: float,
        live_ret: float,
        bt_ret: float,
        live_fills: Sequence[float],
        bt_opens: Sequence[float],
        live_weights: Dict[str, float],
        bt_weights: Dict[str, float],
        psi_max: float = 0.0,
        missed_fills_count: int = 0,
    ) -> Dict[str, Any]:
        """Compute daily implementation shortfall, tracking error, and rolling correlation."""
        lf = np.asarray(live_fills, dtype=np.float64)
        bo = np.asarray(bt_opens, dtype=np.float64)
        valid = (bo > 0) & np.isfinite(lf) & np.isfinite(bo)
        if valid.any():
            impl_shortfall_bps = float(np.mean(np.abs(lf[valid] - bo[valid]) / bo[valid]) * 10_000.0)
        else:
            impl_shortfall_bps = 0.0

        all_syms = set(live_weights) | set(bt_weights)
        weight_te_pct = float(
            sum(abs(float(live_weights.get(s, 0.0)) - float(bt_weights.get(s, 0.0))) for s in all_syms) * 100.0
        )

        hist_live = [float(r["live_ret"]) for r in self.parity_log[-19:]] + [float(live_ret)]
        hist_bt = [float(r["bt_ret"]) for r in self.parity_log[-19:]] + [float(bt_ret)]
        if len(hist_live) >= 5 and np.std(hist_live) > 1e-12 and np.std(hist_bt) > 1e-12:
            rolling_corr = float(np.corrcoef(hist_live, hist_bt)[0, 1])
        else:
            rolling_corr = 1.0 if abs(live_ret - bt_ret) < 1e-3 else 0.0

        parity_ok = bool(
            impl_shortfall_bps <= self.config.max_impl_shortfall_bps
            and weight_te_pct <= self.config.max_weight_te_pct
            and rolling_corr >= self.config.min_rolling_20d_corr
            and psi_max < self.config.max_psi
        )
        entry = {
            "trade_date": str(trade_date),
            "live_nav": round(float(live_nav), 2),
            "bt_nav": round(float(bt_nav), 2),
            "live_ret": float(live_ret),
            "bt_ret": float(bt_ret),
            "impl_shortfall_bps": round(impl_shortfall_bps, 3),
            "weight_te_pct": round(weight_te_pct, 3),
            "rolling_20d_corr": round(rolling_corr, 4),
            "psi_max": round(float(psi_max), 4),
            "missed_fills_count": int(missed_fills_count),
            "parity_ok": parity_ok,
        }
        self.parity_log.append(entry)
        return entry

    def check_live_promotion_eligible(
        self, min_consecutive_days: Optional[int] = None
    ) -> Tuple[bool, Dict[str, Any]]:
        """Require >= min_consecutive_days of consecutive parity_ok=True before live trading."""
        req = min_consecutive_days or self.config.min_consecutive_days
        streak = 0
        for row in reversed(self.parity_log):
            if row.get("parity_ok"):
                streak += 1
            else:
                break
        eligible = streak >= req
        return eligible, {
            "eligible": eligible,
            "consecutive_parity_days": streak,
            "required_days": req,
            "total_days_logged": len(self.parity_log),
        }
