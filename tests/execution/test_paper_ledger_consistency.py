import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from money_maker.core.calendar import SessionBounds
from money_maker.core.clock import ManualClock
from money_maker.core.ids import new_id
from money_maker.execution.broker import OrderRequest, PlaceOutcome
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import FillConfig
from money_maker.execution.ledger import (
    Balance,
    EventCause,
    FillRecord,
    FillSource,
    NewOrder,
    OrderState,
)
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.paper_broker import PaperBroker
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
POLICIES = (BookPolicy(Book.CORE, CapMode.REJECT, None),)


class Snapshot:
    def __init__(self, account: PaperAccount, *, reinvest: bool = False) -> None:
        self.books = FillBooks(BookState(account, reinvest_unsettled=reinvest))

    def bar(self, broker: PaperBroker, fr: BarFrame) -> None:
        self.books = broker.on_bar(fr, self.books, POLICIES).books

    @property
    def account(self) -> PaperAccount:
        return self.books.state(Book.CORE).account


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


DAY = date(2026, 12, 3)


def frame(minute: int, price: str, day: date = DAY) -> BarFrame:
    start = T0 + MINUTE * minute + (day - DAY)
    p = D(price)
    bar = Bar(
        "SOXL",
        start,
        start + MINUTE,
        day,
        MarketSession.REGULAR,
        p,
        p,
        p,
        p,
        D(10_000),
        minute + 1,
    )
    return BarFrame(start, start + MINUTE, day, MarketSession.REGULAR, (bar,))


async def trade(
    broker: PaperBroker,
    snap: Snapshot,
    ledger: InMemoryLedger,
    *,
    session: uuid.UUID,
    side: Side,
    qty: int,
    limit: str,
    minute: int,
    price: str,
    day: date = DAY,
) -> None:
    order_id = new_id()
    await ledger.record_intent(
        NewOrder(
            order_id,
            session,
            str(order_id),
            "SOXL",
            side,
            D(qty),
            D(limit),
            MarketSession.REGULAR,
            T0,
            book=Book.CORE,
        )
    )
    await ledger.transition(order_id, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
    result = await broker.place(
        OrderRequest(
            str(order_id),
            "SOXL",
            side,
            qty,
            D(limit),
            book=Book.CORE,
            session_window=MarketSession.REGULAR,
        )
    )
    assert result.outcome is PlaceOutcome.ACCEPTED
    assert result.broker_order_id is not None
    await ledger.transition(order_id, OrderState.ACCEPTED, cause=EventCause.SEND_RESULT, at=T0)
    snap.bar(broker, frame(minute, price, day))
    ex = (await broker.get_order(result.broker_order_id)).execution
    assert ex.fill_key is not None
    assert ex.average_price is not None
    assert ex.last_filled_at is not None
    fill = FillRecord(
        new_id(),
        order_id,
        ex.fill_key,
        ex.filled_quantity,
        ex.filled_amount,
        ex.average_price,
        ex.fee,
        ex.tax,
        ex.last_filled_at,
        FillSource.PAPER,
        ex.basis,
        settle_date=ex.settlement_date,
    )
    assert await ledger.record_fill(fill, cause=EventCause.POLL)


def test_paper_account_equals_ledger_balances() -> None:
    async def scenario() -> None:
        rates = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(5))
        model = BarFillModel(FillConfig(costs=CostProfile.uniform(rates)), Weekdays())
        snap = Snapshot(
            PaperAccount(cash=D(10_000), holdings=(Holding("SOXL", D(30), D("301.17")),))
        )
        broker = PaperBroker(model, ManualClock(T0), snap.books)
        ledger = InMemoryLedger()
        session = new_id()
        await ledger.record_transfer_in(
            session, "USD", D(10_000), cost=None, event_id=new_id(), at=T0
        )
        await ledger.record_transfer_in(
            session, "SOXL", D(30), cost=D("301.17"), event_id=new_id(), at=T0
        )
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.BUY,
            qty=17,
            limit="11",
            minute=0,
            price="10.37",
        )
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.SELL,
            qty=13,
            limit="9",
            minute=1,
            price="10.91",
        )
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.SELL,
            qty=7,
            limit="9",
            minute=2,
            price="10.13",
        )
        await assert_same_lots(ledger, session, snap.account)
        balances = {b.asset: b for b in await ledger.balances(session)}
        account = snap.account
        holding = account.holding("SOXL")
        assert holding is not None
        assert balances["SOXL"].quantity == holding.quantity == 27
        assert balances["SOXL"].cost_basis == holding.cost
        assert balances["USD"].quantity == account.cash
        assert balances["USD_UNSETTLED"].quantity == account.unsettled_total

    asyncio.run(scenario())


async def assert_same_lots(
    ledger: InMemoryLedger, session: uuid.UUID, account: PaperAccount
) -> None:
    keys = {
        f.broker_fill_key: str(f.fill_id)
        for o in await ledger.orders(session)
        for f in await ledger.fills(o.order_id)
    }
    lots = (await ledger.book_ledger(session, Book.CORE)).lots
    assert [(str(lot.lot_fill_id), lot.settle_date, lot.amount) for lot in lots] == [
        (keys[lot.lot_id], lot.settle_date, lot.amount) for lot in account.unsettled
    ]


def assert_same_books(balances: dict[str, Balance], account: PaperAccount) -> None:
    holding = account.holding("SOXL")
    held = (holding.quantity, holding.cost) if holding is not None else (D(0), D(0))
    soxl = balances.get("SOXL")
    assert ((soxl.quantity, soxl.cost_basis) if soxl else (D(0), D(0))) == held
    usd, unsettled = balances.get("USD"), balances.get("USD_UNSETTLED")
    assert (usd.quantity if usd else D(0)) == account.cash
    assert (unsettled.quantity if unsettled else D(0)) == account.unsettled_total


def test_reinvested_unsettled_lots_settle_per_lot() -> None:

    async def scenario() -> None:
        rates = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(5))
        config = FillConfig(costs=CostProfile.uniform(rates))
        snap = Snapshot(
            PaperAccount(cash=D(100), holdings=(Holding("SOXL", D(30), D("301.17")),)),
            reinvest=True,
        )
        broker = PaperBroker(BarFillModel(config, Weekdays()), ManualClock(T0), snap.books)
        ledger = InMemoryLedger()
        session = new_id()
        await ledger.record_transfer_in(session, "USD", D(100), cost=None, event_id=new_id(), at=T0)
        await ledger.record_transfer_in(
            session, "SOXL", D(30), cost=D("301.17"), event_id=new_id(), at=T0
        )
        for minute, qty, price in ((0, 13, "10.91"), (1, 7, "10.13")):
            await trade(
                broker,
                snap,
                ledger,
                session=session,
                side=Side.SELL,
                qty=qty,
                limit="9",
                minute=minute,
                price=price,
            )
        first, second = snap.account.unsettled
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.BUY,
            qty=17,
            limit="11",
            minute=2,
            price="10.37",
        )
        assert snap.account.cash == 0
        shrunk, kept = snap.account.unsettled
        assert (shrunk.lot_id, kept) == (first.lot_id, second)
        assert 0 < shrunk.amount < first.amount
        assert_same_books({b.asset: b for b in await ledger.balances(session)}, snap.account)
        await assert_same_lots(ledger, session, snap.account)
        due = tuple(lot.lot_fill_id for lot in (await ledger.book_ledger(session, Book.CORE)).lots)
        snap.bar(broker, frame(0, "10.40", date(2026, 12, 4)))
        await ledger.record_settlement(session, book=Book.CORE, lots=due, event_id=new_id(), at=T0)
        assert snap.account.unsettled == ()
        assert_same_books({b.asset: b for b in await ledger.balances(session)}, snap.account)
        await assert_same_lots(ledger, session, snap.account)

    asyncio.run(scenario())


async def book(
    ledger: InMemoryLedger, session: uuid.UUID, side: Side, cost: tuple[str, str, str, str]
) -> None:

    quantity, amount, fee, tax = (D(v) for v in cost)
    order_id = new_id()
    await ledger.record_intent(
        NewOrder(
            order_id,
            session,
            str(order_id),
            "SOXL",
            side,
            quantity,
            D(20),
            MarketSession.REGULAR,
            T0,
            book=Book.CORE,
        )
    )
    await ledger.transition(order_id, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
    await ledger.transition(order_id, OrderState.ACCEPTED, cause=EventCause.SEND_RESULT, at=T0)
    fill = FillRecord(
        new_id(),
        order_id,
        str(order_id),
        quantity,
        amount,
        amount / quantity,
        fee,
        tax,
        T0,
        FillSource.BROKER,
        settle_date=date(2026, 12, 4) if side is Side.SELL else None,
    )
    assert await ledger.record_fill(fill, cause=EventCause.POLL)


def test_tax_is_booked_like_the_ledger() -> None:

    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = new_id()
        await ledger.record_transfer_in(
            session, "USD", D(1000), cost=None, event_id=new_id(), at=T0
        )
        await book(ledger, session, Side.BUY, ("10", "100.37", "0.10", "0.07"))
        await book(ledger, session, Side.SELL, ("4", "44", "0.04", "0.02"))
        account = PaperAccount(cash=D(1000)).apply_buy(
            "SOXL", D(10), D("100.37"), D("0.10"), tax=D("0.07"), reinvest_unsettled=False
        )
        assert account.holding("SOXL") == Holding("SOXL", D(10), D("100.54"))
        account = account.apply_sell(
            "SOXL", D(4), D(44), D("0.04"), tax=D("0.02"), lot_id="f", settle_date=date(2026, 12, 4)
        )
        assert account.unsettled_total == D("43.94")
        assert account.realized_pnl == D("43.94") - D("100.54") * 4 / 10
        assert_same_books({b.asset: b for b in await ledger.balances(session)}, account)

    asyncio.run(scenario())


def test_reinvested_buy_matches_ledger_per_asset() -> None:

    async def scenario() -> None:
        rates = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(5))
        start = PaperAccount(cash=D(100), holdings=(Holding("SOXL", D(30), D("301.17")),))
        snap = Snapshot(start, reinvest=True)
        model = BarFillModel(FillConfig(costs=CostProfile.uniform(rates)), Weekdays())
        broker = PaperBroker(model, ManualClock(T0), snap.books)
        ledger = InMemoryLedger()
        session = new_id()
        await ledger.record_transfer_in(session, "USD", D(100), cost=None, event_id=new_id(), at=T0)
        await ledger.record_transfer_in(
            session, "SOXL", D(30), cost=D("301.17"), event_id=new_id(), at=T0
        )
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.SELL,
            qty=13,
            limit="9",
            minute=0,
            price="10.91",
        )
        await trade(
            broker,
            snap,
            ledger,
            session=session,
            side=Side.BUY,
            qty=17,
            limit="11",
            minute=1,
            price="10.37",
        )
        assert_same_books({b.asset: b for b in await ledger.balances(session)}, snap.account)
        await assert_same_lots(ledger, session, snap.account)

    asyncio.run(scenario())
