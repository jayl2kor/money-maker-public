from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from money_maker.core.errors import InvalidValueError
from money_maker.matching.fill_pricing import (
    buy_price,
    sell_price,
    stop_sell_price,
    stop_touched,
)
from money_maker.matching.market import Bar, BarFrame, Side


class OutcomeReason(StrEnum):
    GAP = "gap"
    STOP_SUPERSEDED = "stop_superseded"
    NOT_TOUCHED = "not_touched"
    INVALID_BAR = "invalid_bar"
    QUANTITY = "quantity"
    MIN_PRICE = "min_price"
    MIN_NOTIONAL = "min_notional"
    INSUFFICIENT_HOLDING = "insufficient_holding"
    INSUFFICIENT_CASH = "insufficient_cash"
    PARTICIPATION = "participation"
    EXPIRED = "expired"
    CLIPPED = "clipped"
    INVALID_BOOK = "invalid_book"


class Judgeable(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def side(self) -> Side: ...

    @property
    def limit_price(self) -> Decimal | None: ...

    @property
    def stop_price(self) -> Decimal | None: ...


def valid_bar(bar: Bar, frame: BarFrame) -> bool:

    return bar.open > 0 and bar.volume > 0 and bar.bar_end == frame.bar_end


def quote(order: Judgeable, bar: Bar, impact: Decimal) -> Decimal | None:

    if order.stop_price is not None:
        return stop_sell_price(bar, order.stop_price, impact)
    if order.limit_price is None:
        msg = f"{order.symbol}: order without limit or stop price"
        raise InvalidValueError(msg)
    if order.side is Side.BUY:
        return buy_price(bar, order.limit_price, impact)
    return sell_price(bar, order.limit_price, impact)


def stop_priority[O: Judgeable](
    orders: Sequence[O], frame: BarFrame
) -> tuple[tuple[O, ...], tuple[O, ...]]:

    hit: set[str] = set()
    for order in orders:
        bar = frame.bar_for(order.symbol)
        if order.stop_price is not None and bar is not None and stop_touched(bar, order.stop_price):
            hit.add(order.symbol)
    kept = tuple(o for o in orders if o.symbol not in hit or o.stop_price is not None)
    superseded = tuple(o for o in orders if o.symbol in hit and o.stop_price is None)
    return kept, superseded


def processing_order[O: Judgeable](orders: Sequence[O]) -> tuple[O, ...]:

    return tuple(
        sorted(orders, key=lambda o: 0 if o.side is Side.BUY and o.limit_price is not None else 1)
    )


@dataclass(frozen=True, slots=True)
class FillCheck:
    side: Side
    quantity: Decimal
    price: Decimal
    notional_with_fee: Decimal
    held: Decimal
    buyable: Decimal
    used: Decimal
    volume: Decimal
    participation: Decimal | None
    min_price: Decimal | None
    min_notional: Decimal | None


def reject_reason(check: FillCheck) -> OutcomeReason | None:

    is_buy = check.side is Side.BUY
    reason: OutcomeReason | None = None
    if check.quantity <= 0:
        reason = OutcomeReason.QUANTITY
    elif check.min_price is not None and not is_buy and check.price < check.min_price:
        reason = OutcomeReason.MIN_PRICE
    elif check.min_notional is not None and is_buy and check.notional_with_fee < check.min_notional:
        reason = OutcomeReason.MIN_NOTIONAL
    elif not is_buy and check.quantity > check.held:
        reason = OutcomeReason.INSUFFICIENT_HOLDING
    elif is_buy and check.notional_with_fee > check.buyable:
        reason = OutcomeReason.INSUFFICIENT_CASH
    elif (
        check.participation is not None
        and check.quantity + check.used > check.volume * check.participation
    ):
        reason = OutcomeReason.PARTICIPATION
    return reason
