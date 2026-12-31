from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.matching.books import Book, BookTransfer

SYMBOLS = ("SOXL", "SOXS")
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class LotValue:
    lot_id: str
    settle_date: date | None
    amount: Decimal


@dataclass(frozen=True, slots=True)
class HoldingValue:
    symbol: str
    quantity: Decimal
    cost: Decimal


@dataclass(frozen=True, slots=True)
class BookValues:
    cash: Decimal
    lots: tuple[LotValue, ...] = ()
    holdings: tuple[HoldingValue, ...] = ()
    income_earned: Decimal = _ZERO
    income_paid: Decimal = _ZERO

    def __post_init__(self) -> None:
        if self.cash < 0:
            msg = f"settled cash must be >= 0, got {self.cash}"
            raise InvalidValueError(msg)

    @property
    def unsettled_total(self) -> Decimal:

        return sum((lot.amount for lot in self.lots), _ZERO)

    @property
    def income_receivable(self) -> Decimal:
        return self.income_earned - self.income_paid

    def quantity(self, symbol: str) -> Decimal:
        return next((h.quantity for h in self.holdings if h.symbol == symbol), _ZERO)

    def buyable(self, *, reinvest_unsettled: bool) -> Decimal:

        return self.cash + (self.unsettled_total if reinvest_unsettled else _ZERO)


def _marked(
    quantities: Mapping[str, Decimal], closes: Mapping[str, Decimal], symbols: Sequence[str]
) -> Decimal:
    total = _ZERO
    for symbol in symbols:
        quantity = quantities.get(symbol, _ZERO)
        if not quantity:
            continue
        close = closes.get(symbol)
        if close is None:
            msg = f"no close for held symbol {symbol}"
            raise InvalidValueError(msg)
        total += quantity * close
    return total


def book_equity(
    values: BookValues, closes: Mapping[str, Decimal], symbols: Sequence[str] = SYMBOLS
) -> Decimal:
    quantities = {h.symbol: h.quantity for h in values.holdings}
    return (
        values.cash
        + values.unsettled_total
        + values.income_receivable
        + _marked(quantities, closes, symbols)
    )


def combined_equity(
    books: Sequence[BookValues], closes: Mapping[str, Decimal], symbols: Sequence[str] = SYMBOLS
) -> Decimal:
    quantities: dict[str, Decimal] = {}
    for book in books:
        for holding in book.holdings:
            quantities[holding.symbol] = quantities.get(holding.symbol, _ZERO) + holding.quantity
    cash = sum((book.cash for book in books), _ZERO)
    lots = sum((lot.amount for book in books for lot in book.lots), _ZERO)
    earned = sum((book.income_earned for book in books), _ZERO)
    paid = sum((book.income_paid for book in books), _ZERO)
    return cash + lots + (earned - paid) + _marked(quantities, closes, symbols)


def with_transfers(
    books: Mapping[Book, BookValues], transfers: Sequence[BookTransfer]
) -> dict[Book, BookValues]:

    moved = dict(books)
    for transfer in transfers:
        sender = moved[transfer.source]
        if transfer.amount > sender.cash:
            msg = f"transfer {transfer.amount} exceeds {transfer.source} settled cash {sender.cash}"
            raise InvalidValueError(msg)
        receiver = moved[transfer.target]
        moved[transfer.source] = replace(sender, cash=sender.cash - transfer.amount)
        moved[transfer.target] = replace(receiver, cash=receiver.cash + transfer.amount)
    return moved
