from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import mean
from typing import Final, Literal

from money_maker.strategy.contracts.wire import Model

type Kind = Literal["original", "entry", "bounded", "price", "fallback"]
KINDS: Final[tuple[Kind, ...]] = ("original", "entry", "bounded", "price", "fallback")


@dataclass(frozen=True, slots=True)
class Allocation:
    long: float
    inverse: float = 0


@dataclass(frozen=True, slots=True)
class AllocationEstimate:
    allocation: Allocation
    excess5: float
    error5: float
    excess_log20: float
    error_log20: float


@dataclass(frozen=True, slots=True)
class AllocationForecast:
    decision_day: date
    signal_day: date
    trained_on: date
    label_end: date
    samples: int
    estimates: tuple[AllocationEstimate, ...]
    inverse5: float
    inverse_error5: float


class ForecastSignal(Model):
    day: date
    volatility: float | None
    stress: bool
    forecast: AllocationForecast | None


class ForecastSeries(Model):
    kind: Kind
    rows: tuple[ForecastSignal, ...]


class ForecastCache(Model):
    series: tuple[ForecastSeries, ...]
    outside_days: tuple[date, ...]


class Momentum(Model):
    day: date
    signal_day: date
    r5: float
    r20: float
    z5: float
    z20: float
    z60: float

    @property
    def score(self) -> float:

        return mean((self.z5, self.z20, self.z60))


class MomentumFeatures(Model):
    rows: tuple[Momentum, ...]


class MarketCue(Model):
    day: date
    signal_day: date
    previous_price: Decimal
    closes_before: tuple[Decimal, ...]
    stage_before: int
    quiet_before: int
    stage: int
    factor: Decimal
    drawdown: Decimal
    recovery: Literal[2, 5]
    momentum: Momentum


class MarketState(Model):
    rows: tuple[MarketCue, ...]
    missing_days: tuple[date, ...]


class ReserveCue(Model):
    day: date
    current_volatility: float | None
    prior_median: float | None
    history_count: int
    extra_pct: Decimal


class Reserves(Model):
    rows: tuple[ReserveCue, ...]


class PullbackSignal(Model):
    day: date
    previous_day: date
    previous_close: Decimal
    mean200: Decimal
    rsi2: Decimal
    oversold_uptrend: bool


class Pullbacks(Model):
    rows: tuple[PullbackSignal, ...]


class Prepared(Model):
    forecasts: ForecastCache
    native: MomentumFeatures
    repaired: MomentumFeatures
    market: MarketState
    reserves: Reserves
    pullbacks: Pullbacks

    def forecast_map(self) -> Mapping[Kind, Mapping[date, ForecastSignal]]:

        return {s.kind: {r.day: r for r in s.rows} for s in self.forecasts.series}
