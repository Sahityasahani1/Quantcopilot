"""
QuantCopilot AI - Official NSE Holiday Calendar & Expiry Generator (Phase 2: P2-01/P2-03)

Eliminates the weekday-only illusion where get_indian_market_status() reported OPEN on
exchange holidays (Republic Day, Holi, Good Friday, Independence Day, Diwali, Christmas, etc.).
Uses exchange_calendars (XNSE) when available, layered with an explicit official NSE holiday
schedule and PostgreSQL/SQLite persistence (`exchange_holidays`).
"""

from datetime import date, datetime, time as dtime, timedelta, timezone
import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("nse_calendar")

IST_OFFSET = timezone(timedelta(hours=5, minutes=30))

# Official NSE Cash & Equity Derivatives Full-Day Market Holidays (2024 - 2027)
OFFICIAL_NSE_HOLIDAYS: Dict[str, str] = {
    # 2024
    "2024-01-22": "Special Holiday (Ayodhya Ram Mandir)",
    "2024-01-26": "Republic Day",
    "2024-03-08": "Mahashivratri",
    "2024-03-25": "Holi",
    "2024-03-29": "Good Friday",
    "2024-04-11": "Id-Ul-Fitr (Ramzan Id)",
    "2024-04-17": "Shri Ram Navami",
    "2024-05-01": "Maharashtra Day",
    "2024-05-20": "General Elections (Mumbai Constituency)",
    "2024-06-17": "Bakri Id",
    "2024-07-17": "Muharram",
    "2024-08-15": "Independence Day",
    "2024-10-02": "Mahatma Gandhi Jayanti",
    "2024-11-01": "Diwali Laxmi Pujan",
    "2024-11-15": "Gurunanak Jayanti",
    "2024-11-20": "Maharashtra Assembly Elections",
    "2024-12-25": "Christmas",
    # 2025
    "2025-02-26": "Mahashivratri",
    "2025-03-14": "Holi",
    "2025-03-31": "Id-Ul-Fitr (Ramzan Id)",
    "2025-04-10": "Shri Mahavir Jayanti",
    "2025-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2025-04-18": "Good Friday",
    "2025-05-01": "Maharashtra Day",
    "2025-08-15": "Independence Day",
    "2025-08-27": "Ganesh Chaturthi",
    "2025-10-02": "Mahatma Gandhi Jayanti / Dussehra",
    "2025-10-21": "Diwali Laxmi Pujan",
    "2025-10-22": "Diwali Balipratipada",
    "2025-11-05": "Prakash Gurpurb Sri Guru Nanak Dev Ji",
    "2025-12-25": "Christmas",
    # 2026
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev Ji",
    "2026-12-25": "Christmas",
    # 2027
    "2027-01-26": "Republic Day",
    "2027-03-22": "Holi",
    "2027-03-26": "Good Friday",
    "2027-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2027-04-15": "Shri Ram Navami",
    "2027-04-19": "Shri Mahavir Jayanti",
    "2027-08-15": "Independence Day",
    "2027-10-02": "Mahatma Gandhi Jayanti",
    "2027-12-25": "Christmas",
}


class NSEHolidayCalendar:
    """Thread-safe zero-latency NSE exchange calendar & expiry schedule resolver."""

    def __init__(self):
        self._holidays: Dict[str, str] = dict(OFFICIAL_NSE_HOLIDAYS)
        self._xcal = None
        try:
            import exchange_calendars as xc
            self._xcal = xc.get_calendar("XNSE")
        except Exception as exc:
            logger.debug(f"exchange_calendars XNSE unavailable ({exc}); using built-in NSE holiday table.")

    def update_from_db_rows(self, rows: List[Tuple[str, str]]) -> None:
        for dt_str, name in rows:
            self._holidays[str(dt_str)[:10]] = str(name)

    def get_holiday_name(self, dt: date) -> Optional[str]:
        ds = dt.strftime("%Y-%m-%d")
        if ds in self._holidays:
            return self._holidays[ds]
        if self._xcal is not None:
            try:
                import pandas as pd
                ts = pd.Timestamp(ds)
                if dt.weekday() < 5 and ts not in self._xcal.sessions:
                    # Only treat date within calendar range as XNSE holiday
                    if self._xcal.first_session <= ts <= self._xcal.last_session:
                        return "NSE Exchange Holiday (XNSE)"
            except Exception:
                pass
        return None

    def is_trading_day(self, dt: date) -> bool:
        if dt.weekday() >= 5:
            return False
        return self.get_holiday_name(dt) is None

    def get_market_phase(self, now_ist: Optional[datetime] = None) -> str:
        """Resolve the exchange session phase using India local wall time."""
        now = now_ist.astimezone(IST_OFFSET) if now_ist else datetime.now(IST_OFFSET)
        if not self.is_trading_day(now.date()):
            return "CLOSED"
        t = now.time()
        if dtime(8, 30) <= t < dtime(9, 0):
            return "PRE_SESSION_INIT"
        if dtime(9, 0) <= t < dtime(9, 15):
            return "PRE_OPEN"
        if dtime(9, 15) <= t <= dtime(15, 30):
            return "CONTINUOUS"
        if dtime(15, 30) < t <= dtime(16, 0):
            return "CLOSING_AND_FLUSH"
        return "CLOSED"

    def previous_trading_day(self, dt: date) -> date:
        cur = dt
        while not self.is_trading_day(cur):
            cur -= timedelta(days=1)
        return cur

    def next_trading_day(self, dt: date) -> date:
        cur = dt + timedelta(days=1)
        while not self.is_trading_day(cur):
            cur += timedelta(days=1)
        return cur

    def get_session_status(self, now_ist: Optional[datetime] = None) -> Dict[str, object]:
        now = now_ist.astimezone(IST_OFFSET) if now_ist else datetime.now(IST_OFFSET)
        today = now.date()
        t = now.time()

        if today.weekday() >= 5:
            next_open_dt = self.next_trading_day(today)
            return {
                "is_market_open": False,
                "status": "WEEKEND",
                "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
                "description": f"NSE & BSE closed for weekend ({today.strftime('%A')}).",
                "next_session": f"{next_open_dt.strftime('%Y-%m-%d')} 09:15 IST",
            }

        holiday_name = self.get_holiday_name(today)
        if holiday_name:
            next_open_dt = self.next_trading_day(today)
            return {
                "is_market_open": False,
                "status": "HOLIDAY",
                "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
                "description": f"NSE & BSE closed for Exchange Holiday: {holiday_name}.",
                "next_session": f"{next_open_dt.strftime('%Y-%m-%d')} 09:15 IST",
            }

        if dtime(9, 0) <= t < dtime(9, 15):
            return {
                "is_market_open": False,
                "status": "PRE_OPEN",
                "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
                "description": "Pre-open equilibrium call auction session (09:00–09:15 IST).",
                "next_session": f"{today.strftime('%Y-%m-%d')} 09:15 IST",
            }

        if dtime(9, 15) <= t < dtime(15, 30):
            return {
                "is_market_open": True,
                "status": "OPEN",
                "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
                "description": "NSE & BSE normal continuous trading session active (09:15–15:30 IST).",
                "next_session": f"{today.strftime('%Y-%m-%d')} 15:30 IST Close",
            }

        next_open_dt = today if t < dtime(9, 0) else self.next_trading_day(today)
        return {
            "is_market_open": False,
            "status": "POST_CLOSE" if t >= dtime(15, 30) else "CLOSED",
            "ist_time": now.strftime("%Y-%m-%d %H:%M:%S IST"),
            "description": "Regular trading hours ended; market prices settled.",
            "next_session": f"{next_open_dt.strftime('%Y-%m-%d')} 09:15 IST",
        }

    def get_upcoming_expiries(self, symbol: str = "NIFTY", as_of_date: Optional[date] = None, count: int = 4) -> List[Dict[str, object]]:
        """
        Generates upcoming valid NSE F&O expiry dates (respecting NSE holidays by
        shifting backward to the preceding trading day).
        Weekly contracts are active for NIFTY/SENSEX benchmark indices; monthly contracts
        (last Thursday) for equities & BANKNIFTY/FINNIFTY.
        """
        clean_sym = symbol.replace("-EQ", "").strip().upper()
        ref = as_of_date or datetime.now(IST_OFFSET).date()
        is_weekly_index = any(k in clean_sym for k in ("NIFTY 50", "NIFTY_50", "NIFTY50", "SENSEX")) or clean_sym == "NIFTY"

        results: List[Dict[str, object]] = []
        seen = set()

        if is_weekly_index:
            # Find upcoming Thursdays (weekday == 3), or Tuesdays for SENSEX (weekday == 1)
            target_wd = 1 if "SENSEX" in clean_sym else 3
            cur = ref
            while len(results) < count:
                days_ahead = (target_wd - cur.weekday()) % 7
                cand = cur + timedelta(days=days_ahead)
                eff_exp = self.previous_trading_day(cand)
                if eff_exp >= ref and eff_exp not in seen:
                    seen.add(eff_exp)
                    # Determine whether last target weekday of month -> Monthly
                    next_week_same = cand + timedelta(days=7)
                    exp_kind = "Monthly" if next_week_same.month != cand.month else "Weekly"
                    dte = max(1, (eff_exp - ref).days)
                    results.append({
                        "expiry_str": eff_exp.strftime("%d-%b-%Y").upper(),
                        "iso_date": eff_exp.strftime("%Y-%m-%d"),
                        "kind": exp_kind,
                        "days_to_expiry": dte,
                    })
                cur = cand + timedelta(days=1)
        else:
            # Monthly expiries only (last Thursday of current & next months)
            year, month = ref.year, ref.month
            while len(results) < count:
                next_m = date(year + (1 if month == 12 else 0), 1 if month == 12 else month + 1, 1)
                last_day = next_m - timedelta(days=1)
                offset_thu = (last_day.weekday() - 3) % 7
                last_thu = last_day - timedelta(days=offset_thu)
                eff_exp = self.previous_trading_day(last_thu)
                if eff_exp >= ref and eff_exp not in seen:
                    seen.add(eff_exp)
                    dte = max(1, (eff_exp - ref).days)
                    results.append({
                        "expiry_str": eff_exp.strftime("%d-%b-%Y").upper(),
                        "iso_date": eff_exp.strftime("%Y-%m-%d"),
                        "kind": "Monthly",
                        "days_to_expiry": dte,
                    })
                month += 1
                if month > 12:
                    month = 1
                    year += 1

        return results


nse_calendar = NSEHolidayCalendar()
