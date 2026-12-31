import asyncio
from collections.abc import Coroutine
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.clock import ManualClock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import BrokerOrderStatus, OrderRequest, PlaceOutcome
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import FillConfig
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.paper_broker import PaperBroker
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
RATES = CostRates(fee_bps=D(10), slippage_bps=D(0), spread_bps=D(0))
POLICIES = (BookPolicy(Book.CORE, CapMode.REJECT, None), BookPolicy(Book.SWING, CapMode.CLIP, None))


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class Driven(PaperBroker):
    books: FillBooks

    def step(self, fr: BarFrame) -> None:
        self.books = self.on_bar(fr, self.books, POLICIES).books


def make_broker(*, cash: str = "1000") -> Driven:
    model = BarFillModel(FillConfig(costs=CostProfile.uniform(RATES)), Weekdays())
    account = PaperAccount(cash=D(cash), holdings=(Holding("SOXL", D(10), D(100)),))
    books = FillBooks(BookState(account))
    broker = Driven(model, ManualClock(T0), books)
    broker.books = books
    return broker


def frame(minute: int, session: MarketSession = MarketSession.REGULAR) -> BarFrame:
    start = T0 + MINUTE * minute
    p = D(10)
    bar = Bar(
        symbol="SOXL",
        bar_start=start,
        bar_end=start + MINUTE,
        trading_day=date(2026, 12, 3),
        session=session,
        open=p,
        high=p,
        low=p,
        close=p,
        volume=D(1000),
        ingest_seq=1,
    )
    return BarFrame(start, start + MINUTE, date(2026, 12, 3), session, (bar,))


def order(
    cid: str = "c1",
    side: Side = Side.BUY,
    *,
    qty: int = 1,
    limit: str = "11",
    book: Book = Book.CORE,
    funding: tuple[FundingLot, ...] | None = None,
) -> OrderRequest:
    return OrderRequest(
        cid,
        "SOXL",
        side,
        qty,
        D(limit),
        book=book,
        session_window=MarketSession.REGULAR,
        funding=funding,
    )


def place(broker: PaperBroker, request: OrderRequest) -> str:
    result = run(broker.place(request))
    assert result.outcome is PlaceOutcome.ACCEPTED, result
    assert result.broker_order_id is not None
    return result.broker_order_id


def status(broker: PaperBroker, oid: str) -> tuple[str, str | None]:
    o = run(broker.get_order(oid))
    return o.status, o.close_reason


def test_on_bar_judges_against_the_caller_snapshot() -> None:

    broker = make_broker(cash="1000")
    oid = place(broker, order(qty=1))
    poor = FillBooks(BookState(PaperAccount(cash=D(5))))
    broker.on_bar(frame(0), poor, POLICIES)
    assert status(broker, oid) == (BrokerOrderStatus.REJECTED, "insufficient_cash")


def test_port_queries_read_the_combined_value_of_the_last_snapshot() -> None:
    broker = make_broker(cash="100")
    assert run(broker.buying_power()) == D(100)
    two = FillBooks(
        BookState(PaperAccount(cash=D(10), holdings=(Holding("SOXL", D(2), D(20)),))),
        BookState(PaperAccount(cash=D(20), holdings=(Holding("SOXL", D(3), D(60)),))),
    )
    broker.on_bar(frame(0), two, POLICIES)
    assert run(broker.buying_power()) == D(30)
    assert run(broker.sellable("SOXL")) == D(5)
    assert [(p.quantity, p.average_price) for p in run(broker.positions())] == [(5, 16)]


def test_clipped_fill_is_partial_then_canceled_clipped() -> None:

    broker = make_broker()
    swing = FillBooks(broker.books.core, BookState(PaperAccount(cash=D(10) * 2 * D("1.001"))))
    oid = place(broker, order(qty=5, book=Book.SWING))
    broker.on_bar(frame(0), swing, POLICIES)
    got = run(broker.get_order(oid))
    assert (got.status, got.close_reason) == (BrokerOrderStatus.CANCELED, "clipped")
    assert got.execution.filled_quantity == 2


def test_funding_lots_reach_the_fill_model() -> None:
    broker = make_broker()
    funded = order(qty=5, book=Book.SWING, funding=(FundingLot(D(1), D(1000)),))
    oid = place(broker, funded)
    swing = FillBooks(broker.books.core, BookState(PaperAccount(cash=D(1000))))
    broker.on_bar(frame(0), swing, POLICIES)
    assert run(broker.get_order(oid)).execution.filled_quantity == 1


def test_session_window_mismatch_cancels_as_expired() -> None:
    broker = make_broker()
    oid = place(broker, order())
    broker.step(frame(0, session=MarketSession.AFTER))
    assert status(broker, oid) == (BrokerOrderStatus.CANCELED, "expired")


def test_order_minimums_reach_the_fill_model() -> None:

    broker = make_broker()
    request = replace(order(qty=1), min_notional=D(20))
    oid = place(broker, request)
    broker.step(frame(0))
    assert status(broker, oid) == (BrokerOrderStatus.REJECTED, "min_notional")
    with pytest.raises(InvalidValueError):
        replace(order(side=Side.SELL, limit="9"), min_notional=D(20))
    with pytest.raises(InvalidValueError):
        replace(order(), min_price=D(9))


def test_order_without_a_book_policy_is_rejected_not_raised() -> None:

    broker = make_broker()
    bad = place(broker, order("c1", book=Book.SWING))
    good = place(broker, order("c2"))
    broker.on_bar(frame(0), broker.books, (POLICIES[0],))
    assert status(broker, bad) == (BrokerOrderStatus.REJECTED, "invalid_book")
    assert status(broker, good)[0] == BrokerOrderStatus.FILLED


def test_sold_out_leg_is_not_a_position() -> None:
    broker = make_broker()
    place(broker, order(side=Side.SELL, qty=10, limit="9"))
    broker.step(frame(0))
    assert run(broker.positions()) == ()


def test_no_paper_only_directive_methods() -> None:

    port = {"place", "cancel", "get_order", "list_orders", "positions", "buying_power", "sellable"}
    public = {name for name in vars(PaperBroker) if not name.startswith("_")}
    assert public - port == {"on_bar"}
