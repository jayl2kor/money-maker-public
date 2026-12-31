import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from money_maker.core.errors import InvalidValueError

_MINUTE = timedelta(minutes=1)


def ensure_utc(value: datetime) -> datetime:

    if value.tzinfo is None or value.utcoffset() is None:
        msg = f"naive datetime is not allowed: {value.isoformat()}"
        raise InvalidValueError(msg)
    return value.astimezone(UTC)


def next_minute_boundary(now: datetime) -> datetime:

    floored = ensure_utc(now).replace(second=0, microsecond=0)
    return floored + _MINUTE


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime: ...

    async def sleep_until_next_minute(self) -> datetime: ...


def _system_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class SystemClock:
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)
    now_source: Callable[[], datetime] = field(default=_system_now)

    def now(self) -> datetime:
        return ensure_utc(self.now_source())

    async def sleep_until_next_minute(self) -> datetime:
        now = self.now()
        target = next_minute_boundary(now)
        await self.sleep((target - now).total_seconds())
        return target


@dataclass(frozen=True, slots=True)
class FixedClock:
    instant: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "instant", ensure_utc(self.instant))

    def now(self) -> datetime:
        return self.instant

    async def sleep_until_next_minute(self) -> datetime:
        return next_minute_boundary(self.instant)


class ManualClock:
    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        target = ensure_utc(value)
        if target < self._now:
            msg = f"clock cannot go backwards: {target.isoformat()} < {self._now.isoformat()}"
            raise InvalidValueError(msg)
        self._now = target

    def advance(self, delta: timedelta) -> datetime:
        self.set(self._now + delta)
        return self._now

    async def sleep_until_next_minute(self) -> datetime:
        self.set(next_minute_boundary(self._now))
        return self._now
