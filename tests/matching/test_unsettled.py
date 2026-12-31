from datetime import date
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.matching.unsettled import (
    UnsettledLot,
    buyable_cash,
    settle_due,
    spend,
    unsettled_total,
)

D = Decimal
A = UnsettledLot("lot-a", date(2026, 12, 7), D(100))
B = UnsettledLot("lot-b", date(2026, 12, 4), D(50))


def test_buyable_cash_adds_lots_only_with_the_reuse_flag() -> None:

    assert unsettled_total((A, B)) == D(150)
    assert buyable_cash(D(30), (A, B), reinvest_unsettled=False) == D(30)
    assert buyable_cash(D(30), (A, B), reinvest_unsettled=True) == D(180)


def test_spend_takes_settled_cash_first() -> None:
    assert spend(D(30), (A, B), D(20), reinvest_unsettled=True) == (D(10), (A, B))


def test_spend_shrinks_lots_in_list_order_and_keeps_cash_at_zero() -> None:

    cash, lots = spend(D(30), (A, B), D(120), reinvest_unsettled=True)
    assert cash == 0
    assert lots == (UnsettledLot("lot-a", date(2026, 12, 7), D(10)), B)


def test_spend_drops_a_lot_used_up_and_continues_with_the_next() -> None:
    cash, lots = spend(D(30), (A, B), D(160), reinvest_unsettled=True)
    assert cash == 0
    assert lots == (UnsettledLot("lot-b", date(2026, 12, 4), D(20)),)


def test_spend_beyond_buyable_cash_is_refused() -> None:
    with pytest.raises(InvalidValueError):
        spend(D(30), (A, B), D("30.01"), reinvest_unsettled=False)
    with pytest.raises(InvalidValueError):
        spend(D(30), (A, B), D("180.01"), reinvest_unsettled=True)


def test_settle_due_releases_lots_on_or_before_the_day_in_list_order() -> None:
    cash, kept, released = settle_due(D(5), (A, B), date(2026, 12, 4))
    assert (cash, kept, released) == (D(55), (A,), (B,))
    assert settle_due(D(5), (A, B), date(2026, 12, 3)) == (D(5), (A, B), ())


def test_lot_values_are_validated() -> None:
    with pytest.raises(InvalidValueError):
        UnsettledLot("", date(2026, 12, 4), D(1))
    with pytest.raises(InvalidValueError):
        UnsettledLot("x", date(2026, 12, 4), D(-1))
