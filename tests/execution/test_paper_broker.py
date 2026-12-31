import asyncio
import subprocess
import sys
from collections.abc import Coroutine
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.clock import ManualClock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import (
    BrokerError,
    BrokerOrderStatus,
    FillBasis,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    PlaceResult,
)
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import BarResult, FillConfig
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.paper_broker import PaperBroker, PaperFaults, PlaceFault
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


class Ledger:
    def __init__(self, books: FillBooks) -> None:
        self.books = books


class Driven(PaperBroker):
    ledger: Ledger

    def step(self, fr: BarFrame) -> BarResult:
        result = self.on_bar(fr, self.ledger.books, POLICIES)
        self.ledger.books = result.books
        return result


def make_broker(
    *,
    cash: str = "1000",
    faults: PaperFaults | None = None,
    judgment_bars: int = 1,
    reinvest: bool = False,
) -> Driven:
    model = BarFillModel(FillConfig(costs=CostProfile.uniform(RATES)), Weekdays())
    account = PaperAccount(cash=D(cash), holdings=(Holding("SOXL", D(10), D(100)),))
    books = FillBooks(BookState(account, reinvest_unsettled=reinvest))
    broker = Driven(model, ManualClock(T0), books, faults=faults, judgment_bars=judgment_bars)
    broker.ledger = Ledger(books)
    return broker


def frame(
    minute: int,
    price: str = "10",
    low: str | None = None,
    seq: int = 1,
    session: MarketSession = MarketSession.REGULAR,
) -> BarFrame:
    start = T0 + MINUTE * minute
    p = D(price)
    bar = Bar(
        symbol="SOXL",
        bar_start=start,
        bar_end=start + MINUTE,
        trading_day=date(2026, 12, 3),
        session=session,
        open=p,
        high=p,
        low=D(low) if low else p,
        close=p,
        volume=D(1000),
        ingest_seq=seq,
    )
    return BarFrame(start, start + MINUTE, date(2026, 12, 3), session, (bar,))


def order(
    cid: str = "c1",
    side: Side = Side.BUY,
    *,
    qty: int = 1,
    limit: str | None = "11",
    stop_price: str | None = None,
    symbol: str = "SOXL",
    book: Book = Book.CORE,
    funding: tuple[FundingLot, ...] | None = None,
) -> OrderRequest:
    return OrderRequest(
        client_order_id=cid,
        symbol=symbol,
        side=side,
        quantity=qty,
        limit_price=D(limit) if limit else None,
        stop_price=D(stop_price) if stop_price else None,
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


def test_place_is_accepted_at_once_and_fills_only_on_a_later_bar() -> None:
    broker = make_broker()
    broker.step(frame(0))
    oid = place(broker, order())
    assert status(broker, oid) == (BrokerOrderStatus.PENDING, None)
    with pytest.raises(InvalidValueError):
        broker.step(frame(0))
    broker.step(frame(1))
    assert status(broker, oid)[0] == BrokerOrderStatus.FILLED


def test_ordered_at_comes_from_the_clock() -> None:
    broker = make_broker()
    oid = place(broker, order())
    assert run(broker.get_order(oid)).ordered_at == T0


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        (order(qty=0), "invalid-quantity"),
        (order(symbol="SOXX"), "invalid-symbol"),
        (order(limit=None), "invalid-price"),
        (order(side=Side.SELL, limit="9", stop_price="8"), "invalid-price"),
        (order(side=Side.BUY, limit="9", stop_price="8"), "invalid-price"),
    ],
)
def test_invalid_requests_are_rejected(request_: OrderRequest, code: str) -> None:
    assert run(make_broker().place(request_)) == PlaceResult(PlaceOutcome.REJECTED, code=code)


def test_order_request_validation() -> None:
    with pytest.raises(InvalidValueError):
        order(cid="")
    with pytest.raises(InvalidValueError):
        order(cid="x" * 37)
    with pytest.raises(InvalidValueError):
        OrderRequest(
            "c", "SOXL", Side.BUY, True, D(1), book=Book.CORE, session_window=MarketSession.REGULAR
        )
    with pytest.raises(InvalidValueError):
        order(side=Side.SELL, limit="9", funding=())
    with pytest.raises(InvalidValueError):
        PlaceResult(PlaceOutcome.ACCEPTED)
    with pytest.raises(InvalidValueError):
        PlaceResult(PlaceOutcome.REJECTED)


def test_unfilled_order_is_canceled_as_expired_after_one_judged_bar() -> None:
    broker = make_broker()
    oid = place(broker, order(limit="5"))
    broker.step(frame(0))
    assert status(broker, oid) == (BrokerOrderStatus.CANCELED, "expired")


def test_judgment_bars_extends_the_order_life() -> None:
    broker = make_broker(judgment_bars=2)
    oid = place(broker, order(limit="5"))
    broker.step(frame(0))
    assert status(broker, oid)[0] == BrokerOrderStatus.PENDING
    broker.step(frame(1))
    assert status(broker, oid) == (BrokerOrderStatus.CANCELED, "expired")
    with pytest.raises(InvalidValueError):
        make_broker(judgment_bars=0)


def test_gap_cancels_every_pending_order_with_reason_gap() -> None:

    broker = make_broker()
    broker.step(frame(0))
    buy_id = place(broker, order("c1"))
    sell_id = place(broker, order("c2", Side.SELL, limit="9"))
    stop_id = place(broker, order("c3", Side.SELL, limit=None, stop_price="9.5"))
    broker.step(frame(5, price="10", low="9"))
    for oid in (buy_id, sell_id, stop_id):
        assert status(broker, oid) == (BrokerOrderStatus.CANCELED, "gap")


def test_fill_model_rejection_ends_order_rejected_with_reason() -> None:
    broker = make_broker(cash="5")
    oid = place(broker, order())
    broker.step(frame(0))
    assert status(broker, oid) == (BrokerOrderStatus.REJECTED, "insufficient_cash")


def test_touched_stop_supersedes_other_orders_of_the_symbol() -> None:
    broker = make_broker()
    buy_id = place(broker, order("c1"))
    stop_id = place(broker, order("c2", Side.SELL, limit=None, stop_price="9.5"))
    broker.step(frame(0, price="10", low="9"))
    assert status(broker, buy_id) == (BrokerOrderStatus.CANCELED, "stop_superseded")
    assert status(broker, stop_id)[0] == BrokerOrderStatus.FILLED


def test_fill_key_and_basis_are_deterministic() -> None:
    keys = []
    for _ in range(2):
        broker = make_broker()
        oid = place(broker, order())
        broker.step(frame(0, seq=77))
        ex = run(broker.get_order(oid)).execution
        keys.append((oid, ex.fill_key, ex.basis))
    assert keys[0] == keys[1]
    oid, fill_key, basis = keys[0]
    assert fill_key == f"{oid}:{(T0 + MINUTE).isoformat()}"
    assert basis == FillBasis("SOXL", T0 + MINUTE, 77, 1)


def test_buying_power_is_settled_cash_minus_reserved_buys() -> None:
    broker = make_broker(cash="1000")
    assert run(broker.buying_power()) == D(1000)
    place(broker, order(qty=10, limit="20"))
    assert run(broker.buying_power()) == D(1000) - D(200) * D("1.001")
    place(broker, order("c2", qty=100, limit="20"))
    assert run(broker.buying_power()) == 0


def test_buying_power_excludes_unsettled_unless_reinvest() -> None:
    for reinvest, expected in ((False, D(0)), (True, D("9.99") * 10 * D("0.999"))):
        broker = make_broker(cash="0", reinvest=reinvest)
        place(broker, order(side=Side.SELL, qty=10, limit="9"))
        broker.step(frame(0, price="9.99"))
        assert run(broker.buying_power()) == expected


def test_positions_report_average_cost() -> None:
    broker = make_broker()
    positions = run(broker.positions())
    assert [(p.symbol, p.quantity, p.average_price) for p in positions] == [("SOXL", 10, 10)]


def test_injected_unknown_with_order_created_then_same_key_returns_original() -> None:
    broker = make_broker(faults=PaperFaults(place=(PlaceFault.UNKNOWN_ACCEPTED,)))
    first = run(broker.place(order()))
    assert first.outcome is PlaceOutcome.UNKNOWN
    again = run(broker.place(order()))
    assert again.outcome is PlaceOutcome.ACCEPTED
    assert len(run(broker.list_orders(OrderQuery(open=True)))) == 1


def test_injected_unknown_without_order() -> None:
    broker = make_broker(faults=PaperFaults(place=(PlaceFault.UNKNOWN_LOST,)))
    assert run(broker.place(order())).outcome is PlaceOutcome.UNKNOWN
    assert run(broker.list_orders(OrderQuery(open=True))) == ()
    assert run(broker.place(order())).outcome is PlaceOutcome.ACCEPTED


@pytest.mark.parametrize(
    ("fault", "outcome"),
    [(PlaceFault.REJECTED, PlaceOutcome.REJECTED), (PlaceFault.NOT_SENT, PlaceOutcome.NOT_SENT)],
)
def test_injected_rejection_and_not_sent(fault: PlaceFault, outcome: PlaceOutcome) -> None:
    broker = make_broker(faults=PaperFaults(place=(fault,)))
    result = run(broker.place(order()))
    assert result.outcome is outcome
    assert result.code
    assert run(broker.list_orders(OrderQuery(open=True))) == ()


def test_injected_query_failure() -> None:
    broker = make_broker(faults=PaperFaults(fail_queries=True))
    oid = place(broker, order())
    for call in (
        broker.get_order(oid),
        broker.list_orders(OrderQuery(open=True)),
        broker.positions(),
        broker.buying_power(),
        broker.sellable("SOXL"),
    ):
        with pytest.raises(BrokerError):
            run(call)


def test_injected_delay() -> None:
    broker = make_broker(faults=PaperFaults(delay_seconds=0.01))
    assert run(broker.place(order())).outcome is PlaceOutcome.ACCEPTED


def test_paper_broker_never_loads_the_gateway() -> None:

    probe = (
        "import sys\n"
        "import money_maker.execution.paper_broker\n"
        "import money_maker.execution.paper_books\n"
        "import money_maker.execution.fill_model\n"
        "loaded = sorted(n for n in sys.modules if n.startswith('money_maker.gateway'))\n"
        "print(','.join(loaded))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert done.stdout.strip() == ""
