"""Immutable inputs to the opening decision."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Final, override

from money_maker.core.errors import InvalidValueError

TICKERS: Final = ("SOXL", "SOXS", "SOXX", "SPY", "QQQ")


@dataclass(frozen=True, slots=True)
class Hours:
    day: date
    start: int
    pre: int
    regular: int
    close: int
    end: int
    opened: int

    def phase(self, minute: int) -> int:
        if not self.start <= minute < self.end:
            raise InvalidValueError("minute outside trading day")
        return int(minute >= self.pre) + int(minute >= self.regular) + int(minute >= self.close)

    def edges(self) -> tuple[int, ...]:
        return (self.start, self.pre, self.regular, self.close, self.end)


@dataclass(frozen=True, slots=True)
class Target:
    at: int
    asset: int
    bps: int
    reason: str = "rebalance"

    def __post_init__(self) -> None:
        if (
            self.at < 0
            or not self.reason
            or not 0 <= self.bps <= 10000
            or not 0 <= self.asset < len(TICKERS)
        ):
            raise InvalidValueError("invalid target or leverage")


@dataclass(frozen=True, slots=True)
class Policy:
    band: int = 350
    attempts: int = 10
    stop: int = 0
    profit: int = 0
    trailing: int = 0
    half: int = 0
    minutes: int = 0
    cooldown: int = 0
    drawdown: int = 0
    scaling: str = "full"

    def __post_init__(self) -> None:
        if (
            not 0 <= self.band <= 10000
            or not 1 <= self.attempts <= 60
            or min(self.minutes, self.cooldown) < 0
            or not all(
                0 <= p <= 10000
                for p in (self.stop, self.profit, self.trailing, self.half, self.drawdown)
            )
            or self.scaling not in ("full", "once", "pyramid", "average", "reduce", "hold")
        ):
            raise InvalidValueError("invalid management policy")

    @property
    def enabled(self) -> bool:
        return any((self.stop, self.profit, self.trailing, self.half, self.minutes))


@dataclass(frozen=True, slots=True)
class Plan:
    schedule: tuple[tuple[Target, ...], ...]
    policy: Policy = field(default_factory=Policy)
    daily: tuple[Policy, ...] = ()

    def __post_init__(self) -> None:
        if not self.schedule or (self.daily and len(self.daily) != len(self.schedule)):
            raise InvalidValueError("empty or inconsistent plan")
        for targets in self.schedule:
            if any(a.at >= b.at for a, b in pairwise(targets)):
                raise InvalidValueError("nonincreasing decision times")

    def rules(self, i: int) -> Policy:
        return self.daily[i] if self.daily else self.policy


@dataclass(frozen=True, slots=True)
class Branch:
    schedules: tuple[Plan, Plan]
    clock_attempts: int
    multiple: int
    calm: tuple[Plan, Plan] | None = None
    activate_bps: int = 0

    def __post_init__(self) -> None:
        if (
            type(self.clock_attempts) is not int
            or not 1 <= self.clock_attempts <= 90
            or type(self.multiple) is not int
            or not 1 <= self.multiple <= 3
            or type(self.activate_bps) is not int
            or not 0 <= self.activate_bps <= 10000
            or (self.calm is None) != (self.activate_bps == 0)
        ):
            raise InvalidValueError("invalid branch parameters")

    def plan(self, held: bool, peak: Decimal, previous: Decimal) -> Plan:
        pair = self.schedules
        if self.calm and (peak - previous) * 10000 < self.activate_bps * peak:
            pair = self.calm
        return pair[int(held)]


@dataclass(frozen=True, slots=True, kw_only=True)
class Switch(Branch):
    primary: Branch
    alternate: Branch
    threshold: int

    @override
    def __post_init__(self) -> None:
        Branch.__post_init__(self)
        if type(self.threshold) is not int or not 0 < self.threshold < 10000:
            raise InvalidValueError("invalid drawdown threshold")
        if (
            self.primary.clock_attempts != self.clock_attempts
            or self.alternate.clock_attempts != self.clock_attempts
        ):
            raise InvalidValueError("incompatible order lifetimes")

    @override
    def plan(self, held: bool, peak: Decimal, previous: Decimal) -> Plan:
        if not 0 < previous <= peak:
            raise InvalidValueError("invalid prior equity")
        use_alternate = (peak - previous) * 10000 >= peak * self.threshold
        return (self.alternate if use_alternate else self.primary).plan(held, peak, previous)


type Actions = tuple[Target, ...]
