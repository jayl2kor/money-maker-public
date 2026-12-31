from datetime import datetime
from decimal import Decimal
from typing import Literal

from money_maker.strategy.contracts.observations import DailyLevels, MacroState
from money_maker.strategy.contracts.wire import Model, Symbol


class Fill(Model):
    sequence: int
    at: datetime
    symbol: Symbol
    side: Literal["buy", "sell"]
    quantity: Decimal
    price: Decimal
    fee: Decimal
    reason: str
    limit_price: Decimal | None = None
    window_start: datetime | None = None
    level: int = 1
    levels: int = 1
    stop_price: Decimal | None = None
    decision_at: datetime | None = None
    indicators: MacroState | None = None
    daily: DailyLevels | None = None
