from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.execution.risk import (
    CHECKS,
    OrderIntent,
    RiskContext,
    RiskLimits,
    RiskReason,
    RiskVerdict,
    check_intent,
    holdings_match,
    risk_rejections,
)
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side

D = Decimal


def intent(symbol: str, side: Side, quantity: int, price: Decimal) -> OrderIntent:
    return OrderIntent(Book.CORE, symbol, side, quantity, price, MarketSession.REGULAR)


NOW = datetime(2026, 12, 3, 15, 31, 10, tzinfo=UTC)

BUY = intent("SOXL", Side.BUY, 20, D("10.5"))
SELL = intent("SOXL", Side.SELL, 20, D("9.5"))
OK = RiskContext(
    now=NOW,
    session_running=True,
    manual_stop=False,
    ledger_writable=True,
    last_bar_end=NOW - timedelta(seconds=10),
    last_close=D(10),
    open_case_symbols=frozenset(),
    holdings_match=True,
    total_budget=D(1000),
    remaining_budget=D(1000),
    buying_power=D(1000),
    sellable=D(100),
    reserved_sell=D(0),
    fee_bps=D(10),
    daily_loss=D(0),
    baseline_equity=D(1000),
    orders_last_minute=0,
    orders_today=0,
)


def reason(intent: OrderIntent = BUY, /, **changes: object) -> RiskReason | None:
    return check_intent(intent, replace(OK, **changes)).reason  # pyright: ignore[reportArgumentType]


def test_clean_intents_pass() -> None:
    assert check_intent(BUY, OK).passed
    assert check_intent(SELL, OK).passed
    assert len(CHECKS) == 11


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"session_running": False}, RiskReason.SESSION_NOT_RUNNING),
        ({"manual_stop": True}, RiskReason.MANUAL_STOP),
        ({"ledger_writable": False}, RiskReason.LEDGER_UNWRITABLE),
    ],
)
def test_1_session_state(changes: dict[str, object], expected: RiskReason) -> None:
    assert reason(**changes) is expected
    assert reason(SELL, **changes) is expected


def test_2_whitelist() -> None:
    assert reason(intent("SOXX", Side.BUY, 1, D(10))) is RiskReason.SYMBOL_NOT_ALLOWED
    assert reason(intent("SOXS", Side.BUY, 1, D(10))) is None


@pytest.mark.parametrize(
    ("age", "expected"),
    [(-1, RiskReason.STALE_DATA), (0, None), (45, None), (46, RiskReason.STALE_DATA)],
)
def test_3_freshness(age: int, expected: RiskReason | None) -> None:
    assert reason(last_bar_end=NOW - timedelta(seconds=age)) is expected


def test_3_no_bar_is_stale() -> None:
    assert reason(last_bar_end=None) is RiskReason.STALE_DATA


def test_4_open_reconciliation_blocks_only_that_symbol() -> None:
    assert reason(open_case_symbols=frozenset({"SOXL"})) is RiskReason.OPEN_RECONCILIATION
    assert reason(open_case_symbols=frozenset({"SOXS"})) is None


def test_5_holdings_mismatch() -> None:
    assert reason(holdings_match=False) is RiskReason.HOLDINGS_MISMATCH


@pytest.mark.parametrize(
    ("quantity", "limit", "expected"),
    [
        (0, "10", RiskReason.INVALID_QUANTITY),
        (1, "11.00", None),
        (1, "9.00", None),
        (1, "11.01", RiskReason.PRICE_OUT_OF_BAND),
        (1, "8.99", RiskReason.PRICE_OUT_OF_BAND),
        (1, "1.05", RiskReason.PRICE_OUT_OF_BAND),
    ],
)
def test_6_quantity_and_price_band(quantity: int, limit: str, expected: RiskReason | None) -> None:
    assert reason(intent("SOXL", Side.SELL, quantity, D(limit))) is expected


def test_6_needs_a_reference_close() -> None:
    assert reason(last_close=None) is RiskReason.NO_REFERENCE_PRICE


def test_7_notional_cap() -> None:
    assert reason(intent("SOXL", Side.SELL, 30, D(10))) is None
    assert reason(intent("SOXL", Side.SELL, 28, D(11))) is RiskReason.ORDER_NOTIONAL_CAP


def test_7_quantity_cap_uses_last_close() -> None:

    sell = intent("SOXL", Side.SELL, 30, D("9.2"))
    assert reason(sell, last_close=D("10.2")) is RiskReason.ORDER_QUANTITY_CAP
    assert reason(replace(sell, quantity=29), last_close=D("10.2")) is None

    sell = intent("SOXL", Side.SELL, 29, D("9.4"))
    assert reason(sell, last_close=D("10.4")) is RiskReason.ORDER_QUANTITY_CAP
    assert reason(replace(sell, quantity=28), last_close=D("10.4")) is None


def test_8_session_budget_includes_fee() -> None:
    cost = 20 * D("10.5") * D("1.001")
    assert reason(remaining_budget=cost) is None
    assert reason(remaining_budget=cost - D("0.01")) is RiskReason.SESSION_BUDGET


def test_8_buying_power() -> None:
    cost = 20 * D("10.5") * D("1.001")
    assert reason(buying_power=cost) is None
    assert reason(buying_power=cost - D("0.01")) is RiskReason.BUYING_POWER
    assert reason(SELL, buying_power=D(0), remaining_budget=D(0)) is None


def test_9_sellable_minus_reserved() -> None:
    assert reason(SELL, sellable=D(20)) is None
    assert reason(SELL, sellable=D(19)) is RiskReason.SELLABLE
    assert reason(SELL, sellable=D(30), reserved_sell=D(11)) is RiskReason.SELLABLE
    assert reason(BUY, sellable=D(0)) is None


def test_10_daily_loss_blocks_buys_only() -> None:
    assert reason(daily_loss=D("99.99")) is None
    assert reason(daily_loss=D(100)) is RiskReason.DAILY_LOSS
    assert reason(SELL, daily_loss=D(500)) is None


def test_10_missing_baseline_blocks_buys() -> None:
    assert reason(baseline_equity=None) is RiskReason.DAILY_LOSS
    assert reason(baseline_equity=D(0)) is RiskReason.DAILY_LOSS
    assert reason(SELL, baseline_equity=None) is None


def test_11_order_rate() -> None:
    assert reason(orders_last_minute=4) is None
    assert reason(orders_last_minute=5) is RiskReason.ORDER_RATE_MINUTE
    assert reason(orders_today=199) is None
    assert reason(orders_today=200) is RiskReason.ORDER_RATE_DAY


def test_checks_run_in_table_order() -> None:
    everything_wrong = {
        "session_running": False,
        "holdings_match": False,
        "orders_today": 999,
        "daily_loss": D(10_000),
    }
    assert reason(**everything_wrong) is RiskReason.SESSION_NOT_RUNNING
    del everything_wrong["session_running"]
    assert reason(**everything_wrong) is RiskReason.HOLDINGS_MISMATCH
    del everything_wrong["holdings_match"]
    assert reason(**everything_wrong) is RiskReason.DAILY_LOSS


def test_a_stop_sell_is_checked_at_its_stop_price() -> None:
    stop = replace(SELL, limit_price=None, stop_price=D("9.5"))
    assert reason(stop) is None
    assert reason(replace(stop, stop_price=D("8.9"))) is RiskReason.PRICE_OUT_OF_BAND
    assert reason(replace(stop, stop_price=None)) is RiskReason.PRICE_OUT_OF_BAND


def test_custom_limits() -> None:
    limits = RiskLimits(max_orders_per_minute=1)
    assert check_intent(BUY, replace(OK, orders_last_minute=1), limits).reason is (
        RiskReason.ORDER_RATE_MINUTE
    )


SWING_BUY = replace(BUY, book=Book.SWING)
SWING_SELL = replace(SELL, book=Book.SWING)
CLIP_SWING = {"clip_books": frozenset({Book.SWING})}


def test_8_9_book_limits_skip_clip_books() -> None:
    assert reason(SWING_BUY, buying_power=D(0), **CLIP_SWING) is None
    assert reason(SWING_SELL, sellable=D(0), **CLIP_SWING) is None
    assert reason(BUY, buying_power=D(0), **CLIP_SWING) is RiskReason.BUYING_POWER
    assert reason(SELL, sellable=D(0), **CLIP_SWING) is RiskReason.SELLABLE
    assert reason(SWING_BUY, buying_power=D(0)) is RiskReason.BUYING_POWER


def test_8_session_budget_still_applies_to_clip_books() -> None:
    assert reason(SWING_BUY, remaining_budget=D(1), **CLIP_SWING) is RiskReason.SESSION_BUDGET


def test_other_checks_still_apply_to_clip_books() -> None:
    assert reason(SWING_BUY, daily_loss=D(100), **CLIP_SWING) is RiskReason.DAILY_LOSS
    assert reason(SWING_SELL, orders_today=200, **CLIP_SWING) is RiskReason.ORDER_RATE_DAY


@pytest.mark.parametrize(
    ("broker", "legs", "expected"),
    [
        ({"SOXL": D(7)}, [("SOXL", D(3)), ("SOXL", D(4))], True),
        ({"SOXL": D(7)}, [("SOXL", D(3)), ("SOXL", D(4)), ("SOXS", D(0))], True),
        ({"SOXL": D(7), "SOXS": D(0)}, [("SOXL", D(7))], True),
        ({}, [("SOXL", D(0)), ("SOXL", D(0))], True),
        ({"SOXL": D(7)}, [("SOXL", D(3))], False),
        ({"SOXL": D(3)}, [("SOXL", D(3)), ("SOXS", D(1))], False),
        ({"SOXL": D(3), "SOXS": D(1)}, [("SOXL", D(3))], False),
    ],
)
def test_holdings_match_sums_books(
    broker: dict[str, Decimal], legs: list[tuple[str, Decimal]], expected: bool
) -> None:
    assert holdings_match(broker, legs) is expected


def test_risk_rejections_skip_baseline_unfilled() -> None:
    verdicts = [
        ("a", RiskVerdict()),
        ("b", RiskVerdict(RiskReason.BUYING_POWER)),
        ("c", RiskVerdict(RiskReason.PRICE_OUT_OF_BAND)),
    ]
    assert risk_rejections(verdicts, frozenset({"b"})) == ("c",)
    assert risk_rejections(verdicts, frozenset({"b", "c"})) == ()
    assert risk_rejections(verdicts, frozenset()) == ("b", "c")
