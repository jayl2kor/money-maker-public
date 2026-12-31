from dataclasses import dataclass
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_amount

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class FundingLot:
    quantity: Decimal
    cash: Decimal

    def __post_init__(self) -> None:
        for name in ("quantity", "cash"):
            if parse_amount(getattr(self, name), field=f"funding {name}") < 0:
                msg = f"funding {name} must be >= 0, got {getattr(self, name)}"
                raise InvalidValueError(msg)


def funding_capacity(lots: tuple[FundingLot, ...], unit: Decimal) -> Decimal:

    if unit <= 0:
        msg = f"funding unit price must be > 0, got {unit}"
        raise InvalidValueError(msg)
    return sum((min(lot.quantity, lot.cash / unit) for lot in lots), _ZERO)
