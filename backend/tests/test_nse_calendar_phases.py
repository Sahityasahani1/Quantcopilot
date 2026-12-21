from datetime import datetime

from app.services.nse_calendar import IST_OFFSET, nse_calendar


def _phase(hour: int, minute: int, second: int = 0) -> str:
    now = datetime(2026, 12, 18, hour, minute, second, tzinfo=IST_OFFSET)
    return nse_calendar.get_market_phase(now)


def test_session_phase_boundaries() -> None:
    assert _phase(8, 29) == "CLOSED"
    assert _phase(8, 30) == "PRE_SESSION_INIT"
    assert _phase(8, 59, 59) == "PRE_SESSION_INIT"
    assert _phase(9, 0) == "PRE_OPEN"
    assert _phase(9, 14, 59) == "PRE_OPEN"
    assert _phase(9, 15) == "CONTINUOUS"
    assert _phase(15, 30) == "CONTINUOUS"
    assert _phase(15, 30, 1) == "CLOSING_AND_FLUSH"
    assert _phase(16, 0) == "CLOSING_AND_FLUSH"
    assert _phase(16, 0, 1) == "CLOSED"


def test_weekends_and_holidays_are_closed() -> None:
    weekend = datetime(2026, 12, 19, 10, 0, tzinfo=IST_OFFSET)
    holiday = datetime(2026, 12, 25, 10, 0, tzinfo=IST_OFFSET)
    assert nse_calendar.get_market_phase(weekend) == "CLOSED"
    assert nse_calendar.get_market_phase(holiday) == "CLOSED"
