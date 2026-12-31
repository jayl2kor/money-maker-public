from datetime import date
from decimal import Decimal

import pytest

from money_maker.core.calendar import XnysCalendar
from money_maker.core.errors import InvalidValueError
from money_maker.matching.cost_basis import released_cost
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import MarketSession
from money_maker.matching.settlement import T1_CUTOVER, settlement_date, settlement_lag
from money_maker.strategy.xnys import calendar_through

D = Decimal


@pytest.fixture(scope="module")
def xnys() -> XnysCalendar:
    return XnysCalendar(start=date(2024, 1, 2), end=date(2026, 12, 31))


def test_t_plus_one_from_cutover_t_plus_two_before() -> None:
    assert date(2024, 5, 28) == T1_CUTOVER
    assert settlement_lag(date(2024, 5, 24)) == 2
    assert settlement_lag(date(2024, 5, 28)) == 1


@pytest.mark.parametrize(
    ("trade", "settle"),
    [
        (date(2024, 5, 23), date(2024, 5, 28)),
        (date(2024, 5, 24), date(2024, 5, 29)),
        (date(2024, 5, 28), date(2024, 5, 29)),
        (date(2026, 11, 25), date(2026, 11, 27)),
        (date(2026, 12, 4), date(2026, 12, 7)),
    ],
)
def test_settlement_counts_trading_sessions(xnys: XnysCalendar, trade: date, settle: date) -> None:
    assert settlement_date(trade, xnys) == settle


@pytest.mark.parametrize(
    ("trade", "settle"),
    [
        (date(2022, 12, 29), date(2023, 1, 3)),
        (date(2026, 12, 31), date(2027, 1, 4)),
    ],
)
def test_the_calendar_of_a_year_reaches_the_first_sessions_of_the_next(
    trade: date, settle: date
) -> None:

    assert settlement_date(trade, calendar_through(trade.year)) == settle


def test_settlement_refuses_a_calendar_without_sessions() -> None:
    class Closed:
        def is_trading_day(self, day: date) -> bool:
            return False

        def session_bounds(self, day: date) -> object:
            raise NotImplementedError

    with pytest.raises(ValueError, match="no trading day"):
        settlement_date(date(2026, 1, 5), Closed())  # pyright: ignore[reportArgumentType]


def test_cost_rates_reject_negative_and_float() -> None:
    with pytest.raises(InvalidValueError):
        CostRates(fee_bps=D(-1), slippage_bps=D(0), spread_bps=D(0))
    with pytest.raises(InvalidValueError):
        CostRates(fee_bps=0.1, slippage_bps=D(0), spread_bps=D(0))  # pyright: ignore[reportArgumentType]


def test_uniform_profile_and_max_fee() -> None:
    rates = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(5))
    profile = CostProfile.uniform(rates)
    assert profile.for_session(MarketSession.PRE) == profile.for_session(MarketSession.REGULAR)
    other = CostProfile(regular=rates, extended=CostRates(D(25), D(0), D(0)))
    assert other.max_fee_bps == D(25)


def test_released_cost_is_always_cost_times_sold_over_held() -> None:

    assert released_cost(D(40), D(400), D(10)) == D(100)
    cost = D(1) / D(11) * D(7)
    assert released_cost(D(3), cost, D(3)) == cost * 3 / 3
    assert cost - released_cost(D(3), cost, D(3)) == D("1E-28")


@pytest.mark.parametrize("sold", [D(0), D(-1), D(5)])
def test_released_cost_refuses_bad_quantities(sold: Decimal) -> None:
    with pytest.raises(InvalidValueError):
        released_cost(D(4), D(40), sold)


@pytest.mark.parametrize("bps", ["10", "20"])
@pytest.mark.parametrize(
    ("price", "quantity"),
    [("25.00", "40"), ("25.382685", "400"), ("10.01", "7"), ("3.5", "3"), ("10.0100", "1")],
)
def test_fee_keeps_the_expected_decimal_form(bps: str, price: str, quantity: str) -> None:

    rates = CostRates(fee_bps=D(bps), slippage_bps=D(0), spread_bps=D(0))
    commission = D(bps) / 10000
    assert rates.commission == commission
    expected = D(price) * D(quantity) * commission
    assert str(rates.fee(D(price) * D(quantity))) == str(expected)


def test_fee_examples_from_the_review() -> None:
    rates = CostRates(fee_bps=D(10), slippage_bps=D(0), spread_bps=D(0))
    assert str(rates.fee(D("25.00") * D(40))) == "1.00000"
    assert str(rates.fee(D("25.382685") * D(400))) == "10.153074000"


@pytest.mark.parametrize(
    ("slippage", "spread"), [("5", "5"), ("15", "30"), ("5", "10"), ("0", "0")]
)
def test_impact_keeps_the_expected_decimal_form(slippage: str, spread: str) -> None:

    rates = CostRates(fee_bps=D(10), slippage_bps=D(slippage), spread_bps=D(spread))
    assert str(rates.impact) == str((D(slippage) + D(spread) / 2) / 10000)
