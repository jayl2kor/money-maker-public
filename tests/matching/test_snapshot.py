from datetime import date
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.matching.books import Book, BookDirectives, BookTransfer
from money_maker.matching.cost_basis import bought_cost
from money_maker.matching.snapshot import (
    BookValues,
    HoldingValue,
    LotValue,
    book_equity,
    combined_equity,
    with_transfers,
)

D = Decimal
CLOSES = {"SOXL": D("10.5"), "SOXS": D("3.25")}


def test_bought_cost_follows_the_expected_order() -> None:

    held = D("0.1234567890123456789012345675")
    amount, fee = D(1), D("0.0000000000000000000000000006")
    assert bought_cost(held, amount, fee) == (held + amount) + fee
    assert bought_cost(held, amount, fee) != held + (amount + fee)
    assert bought_cost(held, amount, fee, D("0.07")) == ((held + amount) + fee) + D("0.07")
    assert str(bought_cost(D(0), D("1.50"), D(0))) == "1.50"


def values(cash: str, *lots: str, soxl: str = "0", soxs: str = "0") -> BookValues:
    return BookValues(
        cash=D(cash),
        lots=tuple(LotValue(f"l{i}", date(2026, 12, 4), D(a)) for i, a in enumerate(lots)),
        holdings=(HoldingValue("SOXL", D(soxl), D(1)), HoldingValue("SOXS", D(soxs), D(1))),
    )


def test_book_equity_is_the_expected_formula() -> None:

    book = values("100", "5", "7", soxl="3", soxs="0")
    assert book_equity(book, CLOSES) == D(100) + (D(5) + D(7)) + D(0) + D(3) * D("10.5")
    with pytest.raises(InvalidValueError):
        book_equity(values("1", soxl="1"), {"SOXS": D(1)})


def test_combined_equity_sums_parts_before_marking() -> None:

    core, swing = values("100", "5", soxl="2"), values("40", "1", soxl="1", soxs="4")
    expected = (D(100) + D(40)) + (D(5) + D(1)) + D(0) + (D(3) * D("10.5") + D(4) * D("3.25"))
    assert combined_equity((core, swing), CLOSES) == expected
    income = BookValues(cash=D(0), income_earned=D(3), income_paid=D(1))
    assert combined_equity((income, income), CLOSES) == D(4)


TINY = "4E-28"


def test_book_equity_adds_the_lot_sum_to_cash_at_28_digits() -> None:

    book = values("1", TINY, TINY)
    assert D(1) + (D(TINY) + D(TINY)) != (D(1) + D(TINY)) + D(TINY)
    assert book_equity(book, CLOSES) == D(1) + (D(TINY) + D(TINY))
    assert str(book_equity(book, CLOSES)) == "1.000000000000000000000000001"


def test_combined_equity_adds_all_lots_to_cash_at_28_digits() -> None:

    core, swing = values("1", TINY), values("0", TINY)
    assert str(combined_equity((core, swing), CLOSES)) == "1.000000000000000000000000001"


def test_zero_legs_are_skipped() -> None:
    assert book_equity(values("1", soxl="0", soxs="0"), {}) == D(1)


def test_transfers_move_settled_cash_both_ways() -> None:
    books = {Book.CORE: values("100"), Book.SWING: values("5")}
    moved = with_transfers(
        books,
        (BookTransfer(Book.CORE, Book.SWING, D(40)), BookTransfer(Book.SWING, Book.CORE, D(45))),
    )
    assert (moved[Book.CORE].cash, moved[Book.SWING].cash) == (D(105), D(0))
    assert books[Book.CORE].cash == D(100)


@pytest.mark.parametrize(
    "transfer",
    [
        BookTransfer(Book.CORE, Book.SWING, D(101)),
        BookTransfer(Book.SWING, Book.CORE, D(6)),
    ],
)
def test_transfer_beyond_settled_cash_is_refused(transfer: BookTransfer) -> None:
    with pytest.raises(InvalidValueError):
        with_transfers({Book.CORE: values("100", "50"), Book.SWING: values("5")}, (transfer,))


@pytest.mark.parametrize(("source", "amount"), [(Book.CORE, "-0.01"), (Book.SWING, "1")])
def test_transfer_shape(source: Book, amount: str) -> None:
    with pytest.raises(InvalidValueError):
        BookTransfer(source, Book.SWING, D(amount))


def test_a_zero_transfer_keeps_the_finer_cash_notation() -> None:

    moved = with_transfers(
        {Book.CORE: values("9000.00"), Book.SWING: values("1000.00")},
        (BookTransfer(Book.CORE, Book.SWING, D("0.0000")),),
    )

    assert [str(moved[b].cash) for b in (Book.CORE, Book.SWING)] == ["9000.0000", "1000.0000"]


def test_directives_flags_and_json() -> None:
    directives = BookDirectives(
        reinvest_unsettled=((Book.CORE, True),),
        transfers=(BookTransfer(Book.CORE, Book.SWING, D("12.50")),),
    )
    assert directives.flag(Book.CORE) is True
    assert directives.flag(Book.SWING) is None
    as_json = directives.to_json()
    assert as_json == {
        "reinvest_unsettled": {"core": True},
        "transfers": [{"source": "core", "target": "swing", "amount": "12.50"}],
    }
    assert BookDirectives.from_json(as_json) == directives
    with pytest.raises(InvalidValueError):
        BookDirectives(reinvest_unsettled=((Book.CORE, True), (Book.CORE, False)))


def test_book_values_helpers() -> None:
    book = values("10", "4", soxl="2")
    assert book.unsettled_total == D(4)
    assert book.quantity("SOXL") == D(2)
    assert book.quantity("SOXX") == D(0)
    assert book.buyable(reinvest_unsettled=True) == D(14)
    assert book.buyable(reinvest_unsettled=False) == D(10)
    with pytest.raises(InvalidValueError):
        BookValues(cash=D(-1))
