from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_amount

_ZERO = Decimal(0)

type Lots = tuple["UnsettledLot", ...]


@dataclass(frozen=True, slots=True)
class UnsettledLot:
    lot_id: str
    settle_date: date
    amount: Decimal

    def __post_init__(self) -> None:
        if not self.lot_id:
            msg = "unsettled lot needs the id of the sell fill that made it"
            raise InvalidValueError(msg)
        if parse_amount(self.amount, field=f"lot {self.lot_id}") < 0:
            msg = f"lot {self.lot_id}: amount must be >= 0, got {self.amount}"
            raise InvalidValueError(msg)


def unsettled_total(lots: Lots) -> Decimal:
    return sum((lot.amount for lot in lots), _ZERO)


def buyable_cash(cash: Decimal, lots: Lots, *, reinvest_unsettled: bool) -> Decimal:

    return cash + (unsettled_total(lots) if reinvest_unsettled else _ZERO)


def spend(
    cash: Decimal, lots: Lots, amount: Decimal, *, reinvest_unsettled: bool
) -> tuple[Decimal, Lots]:

    available = buyable_cash(cash, lots, reinvest_unsettled=reinvest_unsettled)
    if amount > available:
        msg = f"spend {amount} exceeds buyable cash {available}"
        raise InvalidValueError(msg)
    settled = min(cash, amount)
    remaining = amount - settled
    if remaining == 0:
        return cash - settled, lots
    kept: list[UnsettledLot] = []
    for lot in lots:
        used = min(lot.amount, remaining)
        if lot.amount > used:
            kept.append(UnsettledLot(lot.lot_id, lot.settle_date, lot.amount - used))
        remaining -= used
    return cash - settled, tuple(kept)


def settle_due(cash: Decimal, lots: Lots, through: date) -> tuple[Decimal, Lots, Lots]:

    released = tuple(lot for lot in lots if lot.settle_date <= through)
    kept = tuple(lot for lot in lots if lot.settle_date > through)
    return cash + unsettled_total(released), kept, released
