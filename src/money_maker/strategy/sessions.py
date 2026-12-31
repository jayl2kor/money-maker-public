from datetime import date, datetime, time, timedelta
from functools import cache
from typing import Final, Literal, assert_never

from money_maker.core.calendar import NEW_YORK
from money_maker.core.errors import CalendarError
from money_maker.strategy.contracts.intents import MarketPhase
from money_maker.strategy.contracts.session import Session
from money_maker.strategy.xnys import calendar_through, sessions_through

type SessionMode = Literal["regular", "premarket_regular", "all_sessions"]

_MINUTE: Final = timedelta(minutes=1)
_DAY_SHIFT: Final = timedelta(hours=4)
_AFTER_HOURS: Final = timedelta(hours=4)
_PROVIDER_CUTOFF: Final = time(19, 50)


def premarket_open(day: date) -> datetime:

    return datetime.combine(day, time(4), NEW_YORK)


def preparation_time(mode: SessionMode) -> time:

    match mode:
        case "regular":
            return time(9)
        case "premarket_regular":
            return time(3, 30)
        case "all_sessions":
            return time(19, 30)
        case _:
            assert_never(mode)


def execution_open(session: Session, mode: SessionMode) -> datetime:

    match mode:
        case "regular":
            return session.opening
        case "premarket_regular":
            return premarket_open(session.day)
        case "all_sessions":
            return datetime.combine(session.day - timedelta(days=1), time(20), NEW_YORK)
        case _:
            assert_never(mode)


def market_session(session: Session, end: datetime) -> MarketPhase:

    if end <= premarket_open(session.day):
        return "overnight"
    if end > session.closing:
        return "aftermarket"
    return "premarket" if end <= session.opening else "regular"


def execution_close(session: Session, mode: SessionMode) -> datetime:

    if mode == "all_sessions":
        return min(
            session.closing + _AFTER_HOURS,
            datetime.combine(session.day, _PROVIDER_CUTOFF, NEW_YORK),
        )
    return session.closing


def phase_close(session: Session, end: datetime) -> datetime:

    phase = market_session(session, end)
    match phase:
        case "overnight":
            return premarket_open(session.day)
        case "premarket":
            return session.opening
        case "regular":
            return session.closing
        case "aftermarket":
            return execution_close(session, "all_sessions")
        case _:
            assert_never(phase)


def trading_day(end: datetime, mode: SessionMode) -> date:

    local = end.astimezone(NEW_YORK)
    if mode == "all_sessions":
        return (local - _MINUTE + _DAY_SHIFT).date()
    return local.date()


@cache
def session_for(day: date) -> Session:

    sessions = sessions_through(day)
    if not sessions or sessions[-1] != day:
        msg = f"pair_live_not_session: {day.isoformat()}"
        raise CalendarError(msg)
    bounds = calendar_through(day.year).session_bounds(day)
    return Session(
        day=day,
        index=len(sessions) - 1,
        opening=bounds.regular_open,
        closing=bounds.regular_close,
    )


def in_run_window(session: Session, mode: SessionMode, opened_at: datetime, at: datetime) -> bool:

    return execution_open(session, mode) <= opened_at and at <= execution_close(session, mode)
