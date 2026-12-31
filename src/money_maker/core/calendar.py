from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Any, Protocol, cast, runtime_checkable
from zoneinfo import ZoneInfo

import exchange_calendars as xcals  # pyright: ignore[reportMissingTypeStubs]

from money_maker.core.clock import ensure_utc
from money_maker.core.errors import CalendarError, InvalidValueError

NEW_YORK = ZoneInfo("America/New_York")
PREMARKET_OPEN_ET = time(4, 0)
NORMAL_CLOSE_ET = time(16, 0)
NO_ORDER_START_ET = time(19, 50)
AFTERMARKET_CLOSE_ET = time(20, 0)


class SessionKind(StrEnum):
    PREMARKET = "premarket"
    REGULAR = "regular"
    AFTERMARKET = "aftermarket"


@dataclass(frozen=True, slots=True)
class SessionBounds:
    trading_day: date
    premarket_open: datetime
    regular_open: datetime
    regular_close: datetime
    no_order_start: datetime
    aftermarket_close: datetime
    is_early_close: bool

    def session_at(self, ts: datetime) -> SessionKind | None:

        t = ensure_utc(ts)
        if self.premarket_open <= t < self.regular_open:
            return SessionKind.PREMARKET
        if self.regular_open <= t < self.regular_close:
            return SessionKind.REGULAR
        if self.regular_close <= t < self.aftermarket_close:
            return SessionKind.AFTERMARKET
        return None

    def in_no_order_window(self, ts: datetime) -> bool:
        t = ensure_utc(ts)
        return self.no_order_start <= t < self.aftermarket_close


@runtime_checkable
class Calendar(Protocol):
    def is_trading_day(self, day: date) -> bool: ...

    def session_bounds(self, day: date) -> SessionBounds: ...


def _et_to_utc(day: date, wall: time) -> datetime:
    return datetime.combine(day, wall, tzinfo=NEW_YORK).astimezone(UTC)


def _check_date(day: date) -> None:
    raw = cast("object", day)
    if isinstance(raw, datetime) or not isinstance(raw, date):
        msg = f"expected a date (not datetime), got {type(raw).__name__}"
        raise InvalidValueError(msg)


class XnysCalendar:
    def __init__(self, start: date | None = None, end: date | None = None) -> None:
        try:
            self._cal: Any = xcals.get_calendar(  # pyright: ignore[reportUnknownMemberType]
                "XNYS",
                start=start.isoformat() if start else None,
                end=end.isoformat() if end else None,
            )
        except ValueError as exc:
            msg = f"cannot build XNYS calendar for {start}..{end}: {exc}"
            raise CalendarError(msg) from exc
        self._first: date = self._cal.first_session.date()
        self._last: date = self._cal.last_session.date()

    def is_trading_day(self, day: date) -> bool:
        self._check_range(day)
        return bool(self._cal.is_session(day.isoformat()))

    def session_bounds(self, day: date) -> SessionBounds:
        if not self.is_trading_day(day):
            msg = f"{day.isoformat()} is not a trading day on XNYS"
            raise CalendarError(msg)
        key = day.isoformat()
        regular_open = ensure_utc(self._cal.session_open(key).to_pydatetime())
        regular_close = ensure_utc(self._cal.session_close(key).to_pydatetime())
        return SessionBounds(
            trading_day=day,
            premarket_open=_et_to_utc(day, PREMARKET_OPEN_ET),
            regular_open=regular_open,
            regular_close=regular_close,
            no_order_start=_et_to_utc(day, NO_ORDER_START_ET),
            aftermarket_close=_et_to_utc(day, AFTERMARKET_CLOSE_ET),
            is_early_close=regular_close < _et_to_utc(day, NORMAL_CLOSE_ET),
        )

    def sessions_in_range(self, start: date, end: date) -> tuple[date, ...]:

        self._check_range(start)
        self._check_range(end)
        if end < start:
            msg = f"range end {end.isoformat()} is before start {start.isoformat()}"
            raise InvalidValueError(msg)
        found: Any = self._cal.sessions_in_range(start.isoformat(), end.isoformat())
        return tuple(session.date() for session in found)

    def _check_range(self, day: date) -> None:
        _check_date(day)
        if not self._first <= day <= self._last:
            msg = (
                f"{day.isoformat()} is outside the loaded calendar range "
                f"{self._first.isoformat()}..{self._last.isoformat()}"
            )
            raise CalendarError(msg)
