from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.matching.cost_basis import bought_cost, released_cost
from money_maker.matching.unsettled import (
    UnsettledLot,
    buyable_cash,
    settle_due,
    spend,
    unsettled_total,
)

_ZERO = Decimal(0)
_INCOME_RECEIVABLE = Decimal(0)


@dataclass(frozen=True, slots=True)
class Holding:
    symbol: str
    quantity: Decimal
    cost: Decimal


@dataclass(frozen=True, slots=True)
class PaperAccount:
    cash: Decimal
    unsettled: tuple[UnsettledLot, ...] = ()
    holdings: tuple[Holding, ...] = ()
    realized_pnl: Decimal = _ZERO
    fees_paid: Decimal = _ZERO
    marks: tuple[tuple[str, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if self.cash < 0:
            msg = f"settled cash must be >= 0, got {self.cash}"
            raise InvalidValueError(msg)

    def holding(self, symbol: str) -> Holding | None:
        for item in self.holdings:
            if item.symbol == symbol:
                return item
        return None

    def quantity(self, symbol: str) -> Decimal:
        item = self.holding(symbol)
        return item.quantity if item is not None else _ZERO

    @property
    def unsettled_total(self) -> Decimal:
        return unsettled_total(self.unsettled)

    def buyable_cash(self, *, reinvest_unsettled: bool) -> Decimal:
        return buyable_cash(self.cash, self.unsettled, reinvest_unsettled=reinvest_unsettled)

    def apply_buy(  # noqa: PLR0913
        self,
        symbol: str,
        quantity: Decimal,
        notional: Decimal,
        fee: Decimal,
        *,
        reinvest_unsettled: bool,
        tax: Decimal = _ZERO,
    ) -> "PaperAccount":
        total = notional + fee + tax
        cash, lots = spend(self.cash, self.unsettled, total, reinvest_unsettled=reinvest_unsettled)
        held = self.holding(symbol)
        new_holding = Holding(
            symbol,
            (held.quantity if held else _ZERO) + quantity,
            bought_cost(held.cost if held else _ZERO, notional, fee, tax),
        )
        return replace(
            self,
            cash=cash,
            unsettled=lots,
            holdings=_put_holding(self.holdings, symbol, new_holding),
            fees_paid=self.fees_paid + fee,
        )

    def apply_sell(  # noqa: PLR0913
        self,
        symbol: str,
        quantity: Decimal,
        notional: Decimal,
        fee: Decimal,
        *,
        lot_id: str,
        settle_date: date,
        tax: Decimal = _ZERO,
    ) -> "PaperAccount":
        held = self.holding(symbol)
        if held is None or quantity > held.quantity:
            msg = f"sell {quantity} {symbol}: only {self.quantity(symbol)} held"
            raise InvalidValueError(msg)
        released = released_cost(held.quantity, held.cost, quantity)
        new_holding = Holding(symbol, held.quantity - quantity, held.cost - released)
        proceeds = notional - fee - tax
        return replace(
            self,
            unsettled=(*self.unsettled, UnsettledLot(lot_id, settle_date, proceeds)),
            holdings=_put_holding(self.holdings, symbol, new_holding),
            realized_pnl=self.realized_pnl + (proceeds - released),
            fees_paid=self.fees_paid + fee,
        )

    def due_lots(self, through: date) -> tuple[UnsettledLot, ...]:
        return settle_due(self.cash, self.unsettled, through)[2]

    def settle(self, through: date) -> "PaperAccount":

        cash, kept, released = settle_due(self.cash, self.unsettled, through)
        if not released:
            return self
        return replace(self, cash=cash, unsettled=kept)

    def with_cash(self, cash: Decimal) -> "PaperAccount":
        return replace(self, cash=cash)

    def with_marks(self, closes: tuple[tuple[str, Decimal], ...]) -> "PaperAccount":
        merged = dict(self.marks)
        merged.update(closes)
        return replace(self, marks=tuple(sorted(merged.items())))

    def mark(self, symbol: str) -> Decimal | None:
        for name, price in self.marks:
            if name == symbol:
                return price
        return None

    def equity(self) -> Decimal:

        held = sum(
            (
                item.quantity * price
                if (price := self.mark(item.symbol)) is not None
                else item.cost
                for item in self.holdings
                if item.quantity
            ),
            _ZERO,
        )
        return self.cash + self.unsettled_total + _INCOME_RECEIVABLE + held


def combine(*accounts: PaperAccount) -> PaperAccount:

    holdings: dict[str, Holding] = {}
    for account in accounts:
        for item in account.holdings:
            prior = holdings.get(item.symbol, Holding(item.symbol, _ZERO, _ZERO))
            holdings[item.symbol] = Holding(
                item.symbol, prior.quantity + item.quantity, prior.cost + item.cost
            )
    marks: dict[str, Decimal] = {}
    for account in accounts:
        marks.update(account.marks)
    return PaperAccount(
        cash=sum((a.cash for a in accounts), _ZERO),
        unsettled=tuple(lot for a in accounts for lot in a.unsettled),
        holdings=tuple(sorted(holdings.values(), key=lambda item: item.symbol)),
        realized_pnl=sum((a.realized_pnl for a in accounts), _ZERO),
        fees_paid=sum((a.fees_paid for a in accounts), _ZERO),
        marks=tuple(sorted(marks.items())),
    )


def _put_holding(holdings: tuple[Holding, ...], symbol: str, new: Holding) -> tuple[Holding, ...]:
    others = [item for item in holdings if item.symbol != symbol]
    others.append(new)
    return tuple(sorted(others, key=lambda item: item.symbol))
