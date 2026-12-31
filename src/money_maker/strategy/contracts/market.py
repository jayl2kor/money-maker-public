from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from money_maker.strategy.contracts.wire import Model, Symbol

type Positive = Annotated[Decimal, Field(gt=0)]
type NonNegative = Annotated[Decimal, Field(ge=0)]

type MacroSeries = Literal["yield_2y", "yield_10y", "real_10y", "vix"]


class Candle(Model):
    symbol: Symbol
    at: datetime
    opened_at: datetime
    day: date
    open: Positive
    high: Positive
    low: Positive
    close: Positive
    volume: NonNegative
    provenance: str


class Frame(Model):
    at: datetime
    day: date
    soxl: Candle
    soxs: Candle
    additional: tuple[Candle, ...] = ()

    def bar(self, symbol: Symbol) -> Candle:

        if symbol == "SOXL":
            return self.soxl
        if symbol == "SOXS":
            return self.soxs
        for candle in self.additional:
            if candle.symbol == symbol:
                return candle
        msg = f"Missing price for {symbol} at {self.at}"
        raise ValueError(msg)


class MacroObservation(Model):
    series: MacroSeries
    day: date
    value: Decimal | None
    historical_available_at: datetime | None
    system_available_at: datetime
    source_order: str
    provenance: str


class MarketSnapshot(Model):
    captured_at: datetime
    input_hash: str
    frames: tuple[Frame, ...]
    source_bars: int
    unmatched_bars: int
    gap_intervals: int
    spy_daily: tuple[()] = ()
    macro: tuple[MacroObservation, ...] = ()
    daily_history: tuple[Candle, ...] = ()
    economic_history: tuple[()] = ()
    market_history: tuple[()] = ()
    company_events: tuple[()] = ()


type TapeSession = Literal["overnight", "premarket", "regular", "aftermarket", "unverified"]


class TapeBar(Candle):
    session: TapeSession
