from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from functools import lru_cache
from typing import Final

from money_maker.core.calendar import XnysCalendar
from money_maker.core.errors import InvalidValueError

FIRST_SESSION: Final = date(2000, 1, 3)
_MARGIN: Final = timedelta(days=10)


@lru_cache(maxsize=8)
def calendar_through(year: int) -> XnysCalendar:
    return XnysCalendar(start=FIRST_SESSION, end=date(year, 12, 31) + timedelta(days=7))


def sessions_through(day: date) -> tuple[date, ...]:

    return calendar_through(day.year).sessions_in_range(FIRST_SESSION, day)


@lru_cache(maxsize=16)
def exchange_days(year: int) -> tuple[date, ...]:

    start, end = date(year - 1, 1, 1), date(year + 1, 12, 31)
    return XnysCalendar(start - _MARGIN, end + _MARGIN).sessions_in_range(start, end)


def preceding(day: date, count: int) -> tuple[date, ...]:

    days = exchange_days(day.year)
    i = bisect_left(days, day)
    if i < count or i == len(days) or days[i] != day:
        msg = f"Invalid decision session {day}"
        raise InvalidValueError(msg)
    return days[i - count : i]


def remaining(day: date, expiry: date) -> int:

    days = exchange_days(day.year)
    if expiry > days[-1]:
        msg = f"Expiry beyond the selected maturities {expiry}"
        raise InvalidValueError(msg)
    return bisect_right(days, expiry) - bisect_left(days, day)
