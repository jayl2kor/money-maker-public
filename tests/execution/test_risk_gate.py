from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from money_maker.core.ids import new_id
from money_maker.execution.ledger import OrderKind, OrderRecord, OrderState
from money_maker.execution.risk import OrderIntent, RiskReason, RiskVerdict
from money_maker.execution.risk_gate import BookRiskGate, SessionFacts
from money_maker.matching.books import Book
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.snapshot import BookValues, HoldingValue, LotValue

D = Decimal
CORE, SWING = Book.CORE, Book.SWING
END = datetime(2026, 12, 3, 14, 31, tzinfo=UTC)
FACTS = SessionFacts(
    now=END,
    session_running=True,
    manual_stop=False,
    ledger_writable=True,
    open_case_symbols=frozenset(),
    holdings_match=True,
    total_budget=D(10_000),
    remaining_budget=D(10_000),
    fee_bps=D(10),
    daily_loss=D(0),
    baseline_equity=D(10_000),
    orders_last_minute=0,
    orders_today=0,
    clip_books=frozenset({SWING}),
)


def frame(close: str = "10") -> BarFrame:
    start = END - timedelta(minutes=1)
    p = D(close)
    bar = Bar("SOXL", start, END, date(2026, 12, 3), MarketSession.REGULAR, p, p, p, p, D(1), 1)
    return BarFrame(start, END, date(2026, 12, 3), MarketSession.REGULAR, (bar,))


def intent(side: Side, quantity: int, price: str, book: Book = CORE) -> OrderIntent:
    return OrderIntent(book, "SOXL", side, quantity, D(price), MarketSession.REGULAR, tag="t")


BOOKS = {
    CORE: BookValues(
        cash=D(0),
        lots=(LotValue(str(new_id()), date(2026, 12, 4), D(500)),),
        holdings=(HoldingValue("SOXL", D(20), D(200)),),
    ),
    SWING: BookValues(cash=D(0)),
}
OFF = {CORE: False, SWING: False}


def pending_sell(quantity: str, book: Book = CORE) -> OrderRecord:
    oid = new_id()
    return OrderRecord(
        oid,
        new_id(),
        str(oid),
        OrderKind.CREATE,
        None,
        "SOXL",
        Side.SELL,
        D(quantity),
        D(10),
        MarketSession.REGULAR,
        OrderState.ACCEPTED,
        "b",
        END,
        END,
        None,
        None,
        book=book,
    )


def gate(facts: SessionFacts = FACTS) -> BookRiskGate:
    return BookRiskGate(lambda: facts)


def test_turning_reinvest_on_lets_a_reinvest_buy_pass_check_8() -> None:
    buy = (intent(Side.BUY, 20, "10.5"),)
    assert gate()(frame(), buy, BOOKS, OFF, ()) == (RiskVerdict(RiskReason.BUYING_POWER),)
    on = {CORE: True, SWING: False}
    assert gate()(frame(), buy, BOOKS, on, ()) == (RiskVerdict(),)


def test_check_6_uses_the_frame_close_of_the_symbol() -> None:
    sell = (intent(Side.SELL, 1, "11"),)
    assert gate()(frame("10"), sell, BOOKS, OFF, ()) == (RiskVerdict(),)
    assert gate()(frame("9.9"), sell, BOOKS, OFF, ()) == (
        RiskVerdict(RiskReason.PRICE_OUT_OF_BAND),
    )
    stale = replace(FACTS, now=END + timedelta(seconds=46))
    assert gate(stale)(frame(), sell, BOOKS, OFF, ()) == (RiskVerdict(RiskReason.STALE_DATA),)


def test_check_9_counts_open_sells_and_earlier_intents_of_the_book() -> None:
    sell = intent(Side.SELL, 10, "10")
    assert gate()(frame(), (sell,), BOOKS, OFF, (pending_sell("10"),)) == (RiskVerdict(),)
    assert gate()(frame(), (sell,), BOOKS, OFF, (pending_sell("11"),)) == (
        RiskVerdict(RiskReason.SELLABLE),
    )
    assert gate()(frame(), (sell,), BOOKS, OFF, (pending_sell("20", SWING),)) == (RiskVerdict(),)
    assert gate()(frame(), (sell, sell, sell), BOOKS, OFF, ()) == (
        RiskVerdict(),
        RiskVerdict(),
        RiskVerdict(RiskReason.SELLABLE),
    )


def test_clip_books_skip_book_limits_and_counts_add_up() -> None:
    swing_buy = intent(Side.BUY, 1, "10", SWING)
    limited = replace(FACTS, orders_last_minute=3)
    assert gate(limited)(frame(), (swing_buy, swing_buy, swing_buy), BOOKS, OFF, ()) == (
        RiskVerdict(),
        RiskVerdict(),
        RiskVerdict(RiskReason.ORDER_RATE_MINUTE),
    )


def test_each_passed_intent_counts_once_for_the_day() -> None:
    swing_buy = intent(Side.BUY, 1, "10", SWING)
    limited = replace(FACTS, orders_today=198)
    assert gate(limited)(frame(), (swing_buy, swing_buy, swing_buy), BOOKS, OFF, ()) == (
        RiskVerdict(),
        RiskVerdict(),
        RiskVerdict(RiskReason.ORDER_RATE_DAY),
    )


def test_intents_carry_every_order_term() -> None:
    stop = OrderIntent(
        CORE,
        "SOXL",
        Side.SELL,
        2,
        None,
        MarketSession.REGULAR,
        stop_price=D("9.5"),
        tag="stop",
        level=1,
        levels=2,
        intent_seq=3,
        min_price=D(1),
    )
    assert stop.price == D("9.5")
    assert gate()(frame(), (stop,), BOOKS, OFF, ()) == (RiskVerdict(),)
