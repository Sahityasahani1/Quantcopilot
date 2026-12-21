"""Dedicated scheduler worker for MIS square-off, drift monitoring, and SEBI refresh (Phase 4 P4-01/P4-06)."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(REPO_ROOT, "backend")
for path in (REPO_ROOT, BACKEND_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

logger = logging.getLogger("scheduler_worker")
IST = ZoneInfo("Asia/Kolkata")


async def run_scheduler_cycle() -> None:
    from app.database import init_db_pools, close_db_pools
    from app.services.ledger import get_ledger
    from app.services.mis_squareoff import run_mis_squareoff
    from ml_service.drift_monitor import evaluate_drift_snapshot

    await init_db_pools()
    last_sqoff_day = ""
    last_eod_signal_day = ""
    last_parity_day = ""
    try:
        while True:
            now_ist = datetime.now(IST)
            today_str = now_ist.strftime("%Y-%m-%d")
            hhmm = now_ist.hour * 100 + now_ist.minute
            if last_sqoff_day != today_str:
                closed = run_mis_squareoff(get_ledger(), now_ist=now_ist)
                if closed:
                    logger.info("MIS auto-squareoff executed for %d orders on %s", len(closed), today_str)
                    last_sqoff_day = today_str
            if hhmm >= 1540 and last_eod_signal_day != today_str:
                logger.info("Shadow EOD signal snapshot window active (%s 15:40+ IST).", today_str)
                last_eod_signal_day = today_str
            if hhmm >= 1545 and last_parity_day != today_str:
                try:
                    evaluate_drift_snapshot()
                    last_parity_day = today_str
                except Exception as exc:
                    logger.warning("Drift/parity evaluation cycle skipped: %s", exc)
            await asyncio.sleep(60.0)
    finally:
        await close_db_pools()


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    asyncio.run(run_scheduler_cycle())


if __name__ == "__main__":
    main()
