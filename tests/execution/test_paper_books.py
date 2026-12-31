from datetime import date
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.matching.books import Book
from money_maker.matching.unsettled import UnsettledLot

D = Decimal
LOT_A = UnsettledLot("a", date(2026, 12, 7), D(100))
LOT_B = UnsettledLot("b", date(2026, 12, 4), D(50))


def books(core_cash: str = "1000", swing_cash: str = "0") -> FillBooks:
    return FillBooks(
        core=BookState(PaperAccount(cash=D(core_cash), holdings=(Holding("SOXL", D(5), D(50)),))),
        swing=BookState(PaperAccount(cash=D(swing_cash))),
    )


def test_two_transfers_in_one_minute_core_to_swing_then_swing_to_core() -> None:

    after = books().transfer(Book.CORE, Book.SWING, D(100)).transfer(Book.SWING, Book.CORE, D(30))
    assert after.state(Book.CORE).account.cash == D(930)
    assert after.state(Book.SWING).account.cash == D(70)
    assert after.combined().cash == D(1000)


def test_transfer_is_limited_to_the_source_settled_cash() -> None:
    start = FillBooks(
        core=BookState(PaperAccount(cash=D(10), unsettled=(LOT_A,)), reinvest_unsettled=True),
        swing=BookState(PaperAccount(cash=D(0))),
    )
    with pytest.raises(InvalidValueError):
        start.transfer(Book.CORE, Book.SWING, D(11))
    with pytest.raises(InvalidValueError):
        start.transfer(Book.CORE, Book.CORE, D(1))
    with pytest.raises(InvalidValueError):
        start.transfer(Book.CORE, Book.SWING, D(0))
    assert start.transfer(Book.CORE, Book.SWING, D(10)).state(Book.CORE).account.cash == 0


def test_reuse_flag_is_per_book() -> None:
    lots = FillBooks(
        core=BookState(PaperAccount(cash=D(30), unsettled=(LOT_A, LOT_B))),
        swing=BookState(PaperAccount(cash=D(5), unsettled=(LOT_B,))),
    )
    on = lots.with_reinvest(Book.CORE, flag=True)
    assert on.state(Book.CORE).buyable_cash == D(180)
    assert on.state(Book.SWING).buyable_cash == D(5)
    assert on.buyable_cash() == D(185)


def test_reuse_on_then_off_leaves_settled_cash_only_and_differs_from_overdraw() -> None:

    start = FillBooks(
        core=BookState(PaperAccount(cash=D(30), unsettled=(LOT_A, LOT_B)), reinvest_unsettled=True),
        swing=BookState(PaperAccount(cash=D(0))),
    )
    core = start.state(Book.CORE)
    bought = start.with_account(
        Book.CORE,
        core.account.apply_buy("SOXL", D(12), D(120), D(0), reinvest_unsettled=True),
    )
    off = bought.with_reinvest(Book.CORE, flag=False)
    assert off.state(Book.CORE).account.cash == 0
    assert off.state(Book.CORE).account.unsettled == (
        UnsettledLot("a", date(2026, 12, 7), D(10)),
        LOT_B,
    )
    assert off.state(Book.CORE).buyable_cash == 0
    settled = off.settle(date(2026, 12, 4))
    assert settled.state(Book.CORE).buyable_cash == D(50)
    overdraw_cash = D(30) - D(120) + LOT_B.amount
    assert settled.state(Book.CORE).buyable_cash != overdraw_cash


def test_books_are_immutable_values() -> None:
    start = books()
    moved = start.transfer(Book.CORE, Book.SWING, D(1))
    assert start.state(Book.CORE).account.cash == D(1000)
    assert moved is not start
    with pytest.raises(AttributeError):
        start.core = start.swing  # type: ignore[misc]


def test_combined_view_and_marks() -> None:
    marked = books().with_marks((("SOXL", D(12)),))
    assert marked.combined().equity() == D(1000) + D(60)
    assert marked.equity() == D(1060)
