"""Indian cash-equity statutory cost model used by the paper broker."""

from __future__ import annotations

from typing import Dict

# Equity delivery STT is charged on both sides. Intraday STT is sell-side only.
_STT = {
    ("DELIVERY", "BUY"): 0.001,
    ("DELIVERY", "SELL"): 0.001,
    ("INTRADAY", "BUY"): 0.0,
    ("INTRADAY", "SELL"): 0.00025,
    ("OPTIONS_NRML", "BUY"): 0.0,
    ("OPTIONS_NRML", "SELL"): 0.001,
}


def statutory_charges(product_type: str, side: str, turnover: float) -> Dict[str, float]:
    """Return the charge breakdown for one fill. Amounts are in rupees."""
    if turnover < 0:
        raise ValueError("turnover must be non-negative")
    brokerage = min(20.0, turnover * 0.0003)
    stt = turnover * _STT.get((product_type, side), 0.0)
    exchange_fees = turnover * 0.0000345
    sebi_fees = turnover * 0.000001
    stamp_duty = 0.0
    if side == "BUY":
        stamp_duty = turnover * (0.00015 if product_type == "DELIVERY" else 0.00003)
    gst = 0.18 * (brokerage + exchange_fees + sebi_fees)
    total = brokerage + stt + exchange_fees + gst + sebi_fees + stamp_duty
    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_fees": exchange_fees,
        "gst": gst,
        "sebi_fees": sebi_fees,
        "stamp_duty": stamp_duty,
        "total": total,
    }
