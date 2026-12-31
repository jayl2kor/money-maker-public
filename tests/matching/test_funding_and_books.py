from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.matching.books import Book, BookPolicy, CapMode, validate_policies
from money_maker.matching.funding import FundingLot, funding_capacity

D = Decimal


def test_funding_capacity_sums_min_of_quantity_and_cash_over_unit_unrounded() -> None:

    lots = (FundingLot(D(5), D(100)), FundingLot(D("2.5"), D(1000)))

    assert funding_capacity(lots, D(30)) == D(100) / D(30) + D("2.5")
    assert funding_capacity((), D(30)) == 0


def test_funding_lot_values_are_validated() -> None:
    with pytest.raises(InvalidValueError):
        FundingLot(D(-1), D(1))
    with pytest.raises(InvalidValueError):
        FundingLot(D(1), D(-1))
    with pytest.raises(InvalidValueError):
        funding_capacity((FundingLot(D(1), D(1)),), D(0))


def test_book_values_match_the_ledger_check_enum() -> None:
    assert [b.value for b in Book] == ["core", "swing"]
    assert [m.value for m in CapMode] == ["reject", "clip"]


def test_policy_participation_must_be_a_positive_fraction_or_none() -> None:
    assert BookPolicy(Book.CORE, CapMode.REJECT, None).participation is None
    for bad in (D(0), D(-1), D("1.01")):
        with pytest.raises(InvalidValueError):
            BookPolicy(Book.CORE, CapMode.REJECT, bad)


def test_policies_are_an_ordered_list_of_distinct_books() -> None:
    core = BookPolicy(Book.CORE, CapMode.REJECT, D("0.01"))
    swing = BookPolicy(Book.SWING, CapMode.CLIP, D("0.01"))
    assert validate_policies((core, swing)) == (core, swing)
    with pytest.raises(InvalidValueError):
        validate_policies(())
    with pytest.raises(InvalidValueError):
        validate_policies((core, core))
