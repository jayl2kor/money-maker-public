from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from money_maker.strategy.contracts.market import MacroSeries
from money_maker.strategy.contracts.prepared import Allocation
from money_maker.strategy.contracts.wire import Model, Symbol

type IndicatorMode = Literal["off", "lagged_proxy", "strict"]


class MacroValue(Model):
    series: MacroSeries
    day: date
    value: Decimal
    change_5: Decimal | None = None
    available_at: datetime
    assumed: bool
    provenance: str


class MacroState(Model):
    mode: IndicatorMode = "off"
    cutoff: datetime | None = None
    values: tuple[MacroValue, ...] = ()
    missing: tuple[MacroSeries, ...] = ()

    def get(self, series: MacroSeries) -> MacroValue | None:

        return next((value for value in self.values if value.series == series), None)


class DailyLevels(Model):
    symbol: Symbol
    decision_day: date
    bars: int
    first_day: date | None = None
    last_day: date | None = None
    support: Decimal | None = None
    resistance: Decimal | None = None
    mean_20: Decimal | None = None
    mean_60: Decimal | None = None
    mean_120: Decimal | None = None
    rsi_14: Decimal | None = None
    atr_14_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Forecast:
    samples: int
    mean_pct: Decimal
    error_pct: Decimal
    drawdown_pct: Decimal


@dataclass(frozen=True, slots=True)
class Signals:
    minute: Forecast | None
    five: Forecast | None
    hour: Forecast | None
    two_hours: Forecast | None


@dataclass(frozen=True, slots=True)
class ReferenceObservation:
    symbol: Symbol
    at: datetime
    day: date
    minute: int
    minutes_to_close: int
    close: float
    high: float
    low: float
    session_open: float | None = None
    previous_close: float | None = None
    sma5: float | None = None
    sma20: float | None = None
    sma200: float | None = None
    sd20: float | None = None
    ema20: float | None = None
    ema50: float | None = None
    previous_ema20: float | None = None
    rsi2: float | None = None
    previous_rsi2: float | None = None
    prior_rsi2: float | None = None
    atr14: float | None = None
    atr20: float | None = None
    donchian_high20: float | None = None
    donchian_high55: float | None = None
    donchian_low10: float | None = None
    donchian_low20: float | None = None
    orb5_close: float | None = None
    orb15_close: float | None = None
    orb5_high: float | None = None
    orb5_low: float | None = None
    orb15_high: float | None = None
    orb15_low: float | None = None
    vwap: float | None = None
    vwap_sd: float | None = None
    previous_vwap: float | None = None
    noise_sigma: float | None = None
    noise_upper: float | None = None
    noise_lower: float | None = None


@dataclass(frozen=True, slots=True)
class TimingEstimate:
    allocation: Allocation
    mean5: float
    error5: float
    mean20: float
    error20: float


@dataclass(frozen=True, slots=True)
class TimingModel:
    window: int
    trained_on: date
    label_end: date
    samples: int
    estimates: tuple[TimingEstimate, ...]


@dataclass(frozen=True, slots=True)
class TimingForecast:
    decision_day: date
    signal_day: date
    models: tuple[TimingModel, ...]


@dataclass(frozen=True, slots=True)
class RegimeFeatures:
    day: date
    signal_day: date
    close: Decimal
    mean20: Decimal
    mean60: Decimal
    return20: Decimal
    volatility20: Decimal
    efficiency20: Decimal
    drawdown20: Decimal
    atr14: Decimal


@dataclass(frozen=True, slots=True)
class ReserveSignals:
    decision_day: date
    signal_day: date | None = None
    volatility_risk: Decimal | None = None
    recovery: bool = False


class CompanyEvent(Model):
    symbol: Literal["NVDA", "AVGO", "AMD", "MU", "AMAT", "LRCX", "KLAC"]
    accession: str
    public_day: date
    revenue: Annotated[Decimal, Field(gt=0)]
    outlook: Annotated[Decimal, Field(gt=0)]
    revenue_quote: str
    outlook_quote: str
    document_url: str
    document_sha256: str
    index_sha256: str
    basis: Literal["sec_filing_index_end_of_day"] = "sec_filing_index_end_of_day"
