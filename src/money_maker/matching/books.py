from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_amount

_ONE = Decimal(1)


class Book(StrEnum):
    CORE = "core"
    SWING = "swing"


class CapMode(StrEnum):
    REJECT = "reject"
    CLIP = "clip"


@dataclass(frozen=True, slots=True)
class BookPolicy:
    book: Book
    cap_mode: CapMode
    participation: Decimal | None

    def __post_init__(self) -> None:
        if self.participation is None:
            return
        value = parse_amount(self.participation, field=f"{self.book} participation")
        if not 0 < value <= _ONE:
            msg = f"{self.book}: participation must be in (0, 1], got {value}"
            raise InvalidValueError(msg)


def validate_policies(policies: tuple[BookPolicy, ...]) -> tuple[BookPolicy, ...]:

    books = [policy.book for policy in policies]
    if not books or len(books) != len(set(books)):
        msg = f"book policies must name distinct books in processing order, got {books}"
        raise InvalidValueError(msg)
    return policies


@dataclass(frozen=True, slots=True)
class BookTransfer:
    source: Book
    target: Book
    amount: Decimal

    def __post_init__(self) -> None:
        value = parse_amount(self.amount, field="transfer amount")
        if self.source is self.target or value < 0:
            msg = f"transfer needs two books and an amount >= 0, got {self.source}->{self.target}"
            raise InvalidValueError(msg)


@dataclass(frozen=True, slots=True)
class BookDirectives:
    reinvest_unsettled: tuple[tuple[Book, bool], ...] = ()
    transfers: tuple[BookTransfer, ...] = ()

    def __post_init__(self) -> None:
        books = [book for book, _ in self.reinvest_unsettled]
        if len(books) != len(set(books)):
            msg = f"reinvest flags name a book twice: {books}"
            raise InvalidValueError(msg)

    def flag(self, book: Book) -> bool | None:
        return next((flag for name, flag in self.reinvest_unsettled if name is book), None)

    def to_json(self) -> dict[str, object]:

        return {
            "reinvest_unsettled": {book.value: flag for book, flag in self.reinvest_unsettled},
            "transfers": [
                {"source": t.source.value, "target": t.target.value, "amount": str(t.amount)}
                for t in self.transfers
            ],
        }

    @classmethod
    def from_json(cls, value: Mapping[str, Any]) -> "BookDirectives":
        flags: Mapping[str, bool] = value.get("reinvest_unsettled", {})
        transfers: list[Mapping[str, str]] = value.get("transfers", [])
        return cls(
            reinvest_unsettled=tuple((Book(name), bool(flag)) for name, flag in flags.items()),
            transfers=tuple(
                BookTransfer(Book(t["source"]), Book(t["target"]), Decimal(t["amount"]))
                for t in transfers
            ),
        )
