import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, DivisionByZero, InvalidOperation, Overflow
from typing import Final, Self, cast

from money_maker.core.errors import InvalidValueError

type DecimalInput = str | int | Decimal


DECIMAL_CONTEXT: Final = Context(
    prec=28,
    rounding=ROUND_HALF_EVEN,
    Emin=-999999,
    Emax=999999,
    capitals=1,
    clamp=0,
    flags=[],
    traps=[InvalidOperation, DivisionByZero, Overflow],
)


_DECIMAL_RE = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d{1,2})?")
_MAX_LITERAL_LEN = 64


def parse_amount(value: DecimalInput, *, field: str = "value") -> Decimal:

    raw = cast("object", value)
    if isinstance(raw, float):
        msg = f"{field}: float is not allowed for money values; pass str, int or Decimal"
        raise InvalidValueError(msg)
    if isinstance(raw, bool) or not isinstance(raw, str | int | Decimal):
        msg = f"{field}: expected str, int or Decimal, got {type(raw).__name__}"
        raise InvalidValueError(msg)
    if isinstance(raw, Decimal):
        result = raw
    elif isinstance(raw, int):
        result = Decimal(raw)
    else:
        result = _parse_str(raw, field)
    if not result.is_finite():
        msg = f"{field}: value must be finite, got {result}"
        raise InvalidValueError(msg)
    return result


def _parse_str(value: str, field: str) -> Decimal:
    if len(value) > _MAX_LITERAL_LEN:
        msg = f"{field}: literal longer than {_MAX_LITERAL_LEN} chars"
        raise InvalidValueError(msg)
    if not _DECIMAL_RE.fullmatch(value):
        msg = f"{field}: not a plain decimal literal: {value!r}"
        raise InvalidValueError(msg)
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        msg = f"{field}: invalid decimal: {value!r}"
        raise InvalidValueError(msg) from exc


def parse_price(value: DecimalInput, *, field: str = "price") -> Decimal:

    result = parse_amount(value, field=field)
    if result <= 0:
        msg = f"{field}: price must be positive, got {result}"
        raise InvalidValueError(msg)
    return result


def format_decimal(value: Decimal) -> str:

    raw = cast("object", value)
    if not isinstance(raw, Decimal):
        msg = f"expected Decimal, got {type(raw).__name__}"
        raise InvalidValueError(msg)
    if not value.is_finite():
        msg = f"cannot format non-finite Decimal {value}"
        raise InvalidValueError(msg)
    text = format(value, "f")
    return text[1:] if value.is_zero() and text.startswith("-") else text


@dataclass(frozen=True, order=True, slots=True)
class Shares:
    value: int

    def __post_init__(self) -> None:
        raw = cast("object", self.value)
        if isinstance(raw, bool) or not isinstance(raw, int):
            msg = f"Shares requires int, got {type(raw).__name__}"
            raise InvalidValueError(msg)
        if self.value < 0:
            msg = f"Shares must be non-negative, got {self.value}"
            raise InvalidValueError(msg)

    @classmethod
    def parse(cls, value: DecimalInput, *, field: str = "quantity") -> Self:

        amount = parse_amount(value, field=field)
        if amount != amount.to_integral_value():
            msg = f"{field}: whole shares required, got {format_decimal(amount)}"
            raise InvalidValueError(msg)
        return cls(int(amount))

    def to_decimal(self) -> Decimal:
        return Decimal(self.value)
