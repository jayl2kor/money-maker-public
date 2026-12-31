import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest

from money_maker.core.clock import (
    Clock,
    FixedClock,
    ManualClock,
    SystemClock,
    ensure_utc,
    next_minute_boundary,
)
from money_maker.core.errors import InvalidValueError

T = datetime(2026, 3, 9, 14, 30, 15, 250_000, tzinfo=UTC)


def test_ensure_utc_rejects_naive() -> None:
    with pytest.raises(InvalidValueError, match="naive"):
        ensure_utc(datetime(2026, 1, 1, 12, 0))  # noqa: DTZ001


def test_ensure_utc_converts_other_zone() -> None:
    kst = timezone(timedelta(hours=9))
    out = ensure_utc(datetime(2026, 1, 1, 21, 0, tzinfo=kst))
    assert out == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert out.tzinfo is UTC


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (T, datetime(2026, 3, 9, 14, 31, tzinfo=UTC)),
        (datetime(2026, 3, 9, 14, 30, tzinfo=UTC), datetime(2026, 3, 9, 14, 31, tzinfo=UTC)),
        (datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
    ],
)
def test_next_minute_boundary_is_strictly_after(now: datetime, expected: datetime) -> None:
    assert next_minute_boundary(now) == expected


def test_next_minute_boundary_rejects_naive() -> None:
    with pytest.raises(InvalidValueError):
        next_minute_boundary(datetime(2026, 1, 1))  # noqa: DTZ001


def test_system_clock_now_is_utc_aware() -> None:
    now = SystemClock().now()
    assert now.tzinfo is UTC


def test_system_clock_sleeps_until_boundary_with_injected_sleep() -> None:
    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    clock = SystemClock(sleep=fake_sleep, now_source=lambda: T)
    target = asyncio.run(clock.sleep_until_next_minute())
    assert target == datetime(2026, 3, 9, 14, 31, tzinfo=UTC)
    assert delays == [pytest.approx(44.75)]


def test_system_clock_rejects_naive_now_source() -> None:
    clock = SystemClock(now_source=lambda: datetime(2026, 1, 1))  # noqa: DTZ001
    with pytest.raises(InvalidValueError):
        clock.now()


def test_fixed_clock_returns_same_time() -> None:
    clock = FixedClock(T)
    assert clock.now() == T
    assert clock.now() == T
    assert asyncio.run(clock.sleep_until_next_minute()) == datetime(2026, 3, 9, 14, 31, tzinfo=UTC)
    assert clock.now() == T


def test_fixed_clock_rejects_naive() -> None:
    with pytest.raises(InvalidValueError):
        FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001


def test_manual_clock_advance_and_set() -> None:
    clock = ManualClock(T)
    assert clock.advance(timedelta(seconds=30)) == T + timedelta(seconds=30)
    later = datetime(2026, 3, 10, tzinfo=UTC)
    clock.set(later)
    assert clock.now() == later


def test_manual_clock_rejects_going_backwards() -> None:
    clock = ManualClock(T)
    with pytest.raises(InvalidValueError, match="backwards"):
        clock.set(T - timedelta(seconds=1))
    with pytest.raises(InvalidValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))


def test_manual_clock_rejects_naive() -> None:
    with pytest.raises(InvalidValueError):
        ManualClock(datetime(2026, 1, 1))  # noqa: DTZ001
    clock = ManualClock(T)
    with pytest.raises(InvalidValueError):
        clock.set(datetime(2026, 4, 1))  # noqa: DTZ001


def test_manual_clock_sleep_jumps_to_boundary() -> None:
    clock = ManualClock(T)
    target = asyncio.run(clock.sleep_until_next_minute())
    assert target == datetime(2026, 3, 9, 14, 31, tzinfo=UTC)
    assert clock.now() == target


def test_implementations_satisfy_protocol() -> None:
    clocks: list[Clock] = [SystemClock(), FixedClock(T), ManualClock(T)]
    assert all(isinstance(c, Clock) for c in clocks)
