from dataclasses import KW_ONLY, dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import cast

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_price
from money_maker.execution.paper_books import FillBooks
from money_maker.matching.books import Book
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession, Side
from money_maker.matching.rules import OutcomeReason


class FillStatus(StrEnum):
    FILLED = "filled"
    UNFILLED = "unfilled"
    REJECTED = "rejected"
    DROPPED = "dropped"


def check_minimums(
    order_id: str, side: Side, min_notional: Decimal | None, min_price: Decimal | None
) -> None:

    if min_notional is not None and (side is not Side.BUY or min_notional < 0):
        msg = f"{order_id}: min_notional needs a buy and a value >= 0, got {min_notional}"
        raise InvalidValueError(msg)
    if min_price is not None and (side is not Side.SELL or min_price < 0):
        msg = f"{order_id}: min_price needs a sell and a value >= 0, got {min_price}"
        raise InvalidValueError(msg)


def fill_key(order_id: str, bar_end: datetime) -> str:

    return f"{order_id}:{bar_end.isoformat()}"


@dataclass(frozen=True, slots=True)
class FillOrder:
    order_id: str
    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    _: KW_ONLY
    book: Book
    session_window: MarketSession
    tag: str = ""
    level: int | None = None
    levels: int | None = None
    intent_seq: int | None = None
    funding: tuple[FundingLot, ...] | None = None
    min_notional: Decimal | None = None
    min_price: Decimal | None = None

    def __post_init__(self) -> None:
        raw = cast("object", self.quantity)
        if isinstance(raw, bool) or not isinstance(raw, int):
            msg = f"{self.order_id}: whole-share int quantity required, got {raw!r}"
            raise InvalidValueError(msg)
        if self.limit_price is not None:
            parse_price(self.limit_price, field="limit_price")
        if self.stop_price is not None:
            parse_price(self.stop_price, field="stop_price")
        has_limit = self.limit_price is not None
        has_stop = self.stop_price is not None
        valid = has_limit and not has_stop if self.side is Side.BUY else has_limit != has_stop
        if not valid:
            msg = (
                f"{self.order_id}: a buy needs a limit price; a sell needs exactly one of "
                "limit price or stop price"
            )
            raise InvalidValueError(msg)
        if self.funding is not None and self.side is not Side.BUY:
            msg = f"{self.order_id}: only a buy carries funding lots"
            raise InvalidValueError(msg)
        check_minimums(self.order_id, self.side, self.min_notional, self.min_price)

    @property
    def is_conditional(self) -> bool:
        return self.limit_price is not None or self.stop_price is not None

    def with_quantity(self, quantity: int) -> "FillOrder":
        return replace(self, quantity=quantity)


@dataclass(frozen=True, slots=True)
class FillConfig:
    costs: CostProfile


@dataclass(frozen=True, slots=True)
class SimFill:
    order_id: str
    book: Book
    symbol: str
    side: Side
    quantity: int
    price: Decimal
    amount: Decimal
    fee: Decimal
    filled_at: datetime
    window_start: datetime
    bar_end: datetime
    ingest_seq: int
    settle_date: date | None
    tag: str = ""
    level: int | None = None
    levels: int | None = None


@dataclass(frozen=True, slots=True)
class OrderOutcome:
    order_id: str
    book: Book
    status: FillStatus
    reason: OutcomeReason | None = None
    fill: SimFill | None = None


@dataclass(frozen=True, slots=True)
class Settlement:
    book: Book
    lot_id: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class BarResult:
    books: FillBooks
    outcomes: tuple[OrderOutcome, ...]
    settlements: tuple[Settlement, ...]
    rates: CostRates

    @property
    def equity(self) -> Decimal:

        return self.books.equity()


def outcome(order: FillOrder, status: FillStatus, reason: OutcomeReason) -> OrderOutcome:
    return OrderOutcome(order.order_id, order.book, status, reason)
