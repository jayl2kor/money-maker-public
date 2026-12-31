from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from money_maker.core.clock import ensure_utc
from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_amount

BAR_LENGTH = timedelta(minutes=1)


class MarketSession(StrEnum):
    DAY = "day"
    PRE = "pre"
    REGULAR = "regular"
    AFTER = "after"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    bar_start: datetime
    bar_end: datetime
    trading_day: date
    session: MarketSession
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    ingest_seq: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "bar_start", ensure_utc(self.bar_start))
        object.__setattr__(self, "bar_end", ensure_utc(self.bar_end))
        if self.bar_end - self.bar_start != BAR_LENGTH:
            msg = f"{self.symbol}: bar must span one minute, got {self.bar_start}..{self.bar_end}"
            raise InvalidValueError(msg)
        for name in ("open", "high", "low", "close", "volume"):
            parse_amount(getattr(self, name), field=f"{self.symbol}.{name}")
        if self.low > self.high:
            msg = f"{self.symbol}: low {self.low} above high {self.high}"
            raise InvalidValueError(msg)


@dataclass(frozen=True, slots=True)
class BarFrame:
    bar_start: datetime
    bar_end: datetime
    trading_day: date
    session: MarketSession
    bars: tuple[Bar, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "bar_start", ensure_utc(self.bar_start))
        object.__setattr__(self, "bar_end", ensure_utc(self.bar_end))
        if self.bar_end - self.bar_start != BAR_LENGTH:
            msg = f"frame must span one minute, got {self.bar_start}..{self.bar_end}"
            raise InvalidValueError(msg)
        symbols = [bar.symbol for bar in self.bars]
        if len(symbols) != len(set(symbols)):
            msg = f"frame {self.bar_end.isoformat()} has duplicate symbols: {symbols}"
            raise InvalidValueError(msg)

    def bar_for(self, symbol: str) -> Bar | None:
        for bar in self.bars:
            if bar.symbol == symbol:
                return bar
        return None

    def closes(self) -> tuple[tuple[str, Decimal], ...]:
        return tuple((bar.symbol, bar.close) for bar in self.bars)
