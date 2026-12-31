from datetime import date, timedelta

from money_maker.core.calendar import Calendar

T1_CUTOVER = date(2024, 5, 28)
_ONE_DAY = timedelta(days=1)

_MAX_SCAN_DAYS = 31


def settlement_lag(trade_day: date) -> int:

    return 1 if trade_day >= T1_CUTOVER else 2


def settlement_date(trade_day: date, calendar: Calendar) -> date:

    remaining = settlement_lag(trade_day)
    day = trade_day
    scanned = 0
    while remaining > 0:
        day += _ONE_DAY
        scanned += 1
        if scanned > _MAX_SCAN_DAYS:
            msg = f"no trading day within {_MAX_SCAN_DAYS} days after {trade_day.isoformat()}"
            raise ValueError(msg)
        if calendar.is_trading_day(day):
            remaining -= 1
    return day
