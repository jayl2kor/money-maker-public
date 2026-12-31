from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.execution.paper_account import Holding, PaperAccount, combine
from money_maker.matching.market import Bar, BarFrame, MarketSession
from money_maker.matching.unsettled import UnsettledLot

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
LOT_A = UnsettledLot("a", date(2026, 12, 7), D(100))
LOT_B = UnsettledLot("b", date(2026, 12, 4), D(50))


def bar(symbol: str = "SOXL", end: datetime = T0 + MINUTE, low: str = "9") -> Bar:
    return Bar(
        symbol,
        T0,
        end,
        date(2026, 12, 3),
        MarketSession.REGULAR,
        D(10),
        D(11),
        D(low),
        D(10),
        D(1),
        1,
    )


def test_bar_must_span_one_minute_and_be_consistent() -> None:
    with pytest.raises(InvalidValueError):
        bar(end=T0 + 2 * MINUTE)
    with pytest.raises(InvalidValueError):
        bar(low="12")
    with pytest.raises(InvalidValueError):
        Bar(
            "SOXL",
            T0,
            T0 + MINUTE,
            date(2026, 12, 3),
            MarketSession.REGULAR,
            10.0,  # pyright: ignore[reportArgumentType]
            D(11),
            D(9),
            D(10),
            D(1),
            1,
        )


def test_frame_must_span_one_minute_without_duplicate_symbols() -> None:
    with pytest.raises(InvalidValueError):
        BarFrame(T0, T0 + 2 * MINUTE, date(2026, 12, 3), MarketSession.REGULAR, ())
    with pytest.raises(InvalidValueError):
        BarFrame(T0, T0 + MINUTE, date(2026, 12, 3), MarketSession.REGULAR, (bar(), bar()))
    frame = BarFrame(T0, T0 + MINUTE, date(2026, 12, 3), MarketSession.REGULAR, (bar(),))
    assert frame.bar_for("SOXS") is None
    assert frame.closes() == (("SOXL", D(10)),)


def test_account_refuses_unfunded_buy_and_oversell() -> None:
    account = PaperAccount(cash=D(10), holdings=(Holding("SOXL", D(1), D(10)),))
    with pytest.raises(InvalidValueError):
        account.apply_buy("SOXL", D(1), D(10), D("0.01"), reinvest_unsettled=False)
    with pytest.raises(InvalidValueError):
        account.apply_sell("SOXL", D(2), D(20), D(0), lot_id="f", settle_date=date(2026, 12, 4))
    with pytest.raises(InvalidValueError):
        account.apply_sell("SOXS", D(1), D(10), D(0), lot_id="f", settle_date=date(2026, 12, 4))


def test_settled_cash_never_goes_below_zero() -> None:

    with pytest.raises(InvalidValueError):
        PaperAccount(cash=D(-1))


def test_reinvesting_buy_spends_cash_then_lots_in_list_order() -> None:

    account = PaperAccount(cash=D(30), unsettled=(LOT_A, LOT_B))
    after = account.apply_buy("SOXL", D(12), D(119), D(1), reinvest_unsettled=True)
    assert after.cash == 0
    assert after.unsettled == (UnsettledLot("a", date(2026, 12, 7), D(10)), LOT_B)
    assert after.holding("SOXL") == Holding("SOXL", D(12), D(120))


def test_sell_books_a_lot_named_by_the_sell_fill() -> None:
    account = PaperAccount(cash=D(0), holdings=(Holding("SOXL", D(4), D(40)),))
    after = account.apply_sell(
        "SOXL", D(1), D(11), D(1), lot_id="fill-1", settle_date=date(2026, 12, 4)
    )
    assert after.unsettled == (UnsettledLot("fill-1", date(2026, 12, 4), D(10)),)
    assert after.realized_pnl == D(0)


def test_due_lots_and_settle() -> None:
    account = PaperAccount(cash=D(1), unsettled=(LOT_A, LOT_B))
    assert account.due_lots(date(2026, 12, 4)) == (LOT_B,)
    settled = account.settle(date(2026, 12, 4))
    assert (settled.cash, settled.unsettled) == (D(51), (LOT_A,))


def test_equity_marks_holdings_and_falls_back_to_cost() -> None:
    account = PaperAccount(
        cash=D(5), holdings=(Holding("SOXL", D(2), D(20)), Holding("SOXS", D(1), D(7)))
    )
    assert account.equity() == D(5) + D(20) + D(7)
    marked = account.with_marks((("SOXL", D(12)),))
    assert marked.equity() == D(5) + D(24) + D(7)
    assert marked.mark("SOXS") is None
    assert marked.settle(date(2026, 12, 4)) is marked


def test_combine_sums_cash_concatenates_lots_and_sums_holdings() -> None:

    core = PaperAccount(
        cash=D(10),
        unsettled=(LOT_A,),
        holdings=(Holding("SOXL", D(2), D(20)),),
        realized_pnl=D(1),
        fees_paid=D("0.1"),
    )
    swing = PaperAccount(
        cash=D(5),
        unsettled=(LOT_B,),
        realized_pnl=D(2),
        fees_paid=D("0.2"),
        holdings=(Holding("SOXL", D(1), D(9)), Holding("SOXS", D(3), D(30))),
    )
    combined = combine(core, swing)
    assert combined.cash == D(15)
    assert combined.unsettled == (LOT_A, LOT_B)
    assert combined.holdings == (Holding("SOXL", D(3), D(29)), Holding("SOXS", D(3), D(30)))
    assert (combined.realized_pnl, combined.fees_paid) == (D(3), D("0.3"))


def test_full_sale_keeps_a_zero_leg_with_the_residual_cost() -> None:

    cost = D(1) / D(11) * D(7)
    account = PaperAccount(cash=D(100), holdings=(Holding("SOXL", D(3), cost),))
    sold = account.apply_sell("SOXL", D(3), D(30), D(0), lot_id="f", settle_date=date(2026, 12, 4))
    assert sold.holding("SOXL") == Holding("SOXL", D(0), D("1E-28"))
    assert sold.equity() == D(100) + D(30)
    bought = sold.apply_buy("SOXL", D(1), D(10), D("0.01"), reinvest_unsettled=False)
    assert bought.holding("SOXL") == Holding("SOXL", D(1), D("1E-28") + D(10) + D("0.01"))


def test_buy_cost_adds_amount_then_fee() -> None:

    cost, amount, fee = D("1234567890123456789012345.678"), D("0.0004"), D("0.0004")
    account = PaperAccount(cash=D(1), holdings=(Holding("SOXL", D(1), cost),))
    bought = account.apply_buy("SOXL", D(1), amount, fee, reinvest_unsettled=False)
    held = bought.holding("SOXL")
    assert held is not None
    assert held.cost == (cost + amount) + fee != cost + (amount + fee)


def test_equity_uses_the_expected_addition_order() -> None:

    cash = D("1234567890123456789012345.678")
    account = PaperAccount(
        cash=cash, holdings=(Holding("SOXL", D(1), D(1)), Holding("SOXS", D(1), D(1)))
    ).with_marks((("SOXL", D("0.0004")), ("SOXS", D("0.0004"))))
    expected = cash + D(0) + D(0) + sum((D("0.0004"), D("0.0004")), D(0))
    assert account.equity() == expected
    assert expected != cash + D("0.0004") + D("0.0004")
