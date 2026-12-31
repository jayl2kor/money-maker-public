import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Context, Decimal, localcontext

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.ids import new_id
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import (
    BarResult,
    FillConfig,
    FillOrder,
    FillStatus,
    Settlement,
    fill_key,
)
from money_maker.execution.ledger import (
    EventCause,
    FillRecord,
    FillSource,
    NewOrder,
    OrderState,
)
from money_maker.execution.ledger_decisions import StateRecord
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.risk import RiskVerdict
from money_maker.execution.step import Evaluation, Step, StepSnapshot
from money_maker.matching.books import Book, BookDirectives, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.rules import OutcomeReason
from money_maker.matching.unsettled import UnsettledLot
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
DAY = date(2026, 12, 3)
T0 = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
REG, PRE, AFTER, NIGHT = (
    MarketSession.REGULAR,
    MarketSession.PRE,
    MarketSession.AFTER,
    MarketSession.DAY,
)
V104 = (
    BookPolicy(Book.CORE, CapMode.REJECT, D("0.01")),
    BookPolicy(Book.SWING, CapMode.CLIP, D("0.01")),
)
FREE = CostRates(fee_bps=D(0), slippage_bps=D(0), spread_bps=D(0))
FEE10 = CostRates(fee_bps=D(10), slippage_bps=D(0), spread_bps=D(0))
FILLED, REJECTED, DROPPED = FillStatus.FILLED, FillStatus.REJECTED, FillStatus.DROPPED


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


def frame(
    session: MarketSession,
    *,
    minute: int = 0,
    prices: tuple[str, str, str, str] = ("100", "100", "100", "100"),
    volume: str = "1000",
) -> BarFrame:
    start = T0 + MINUTE * minute
    o, h, low, c = (D(p) for p in prices)
    bar = Bar("SOXL", start, start + MINUTE, DAY, session, o, h, low, c, D(volume), 1)
    return BarFrame(start, start + MINUTE, DAY, session, (bar,))


def run(
    start: FillBooks,
    orders: list[FillOrder],
    fr: BarFrame,
    rates: CostRates = FREE,
    prev: datetime | None = None,
) -> BarResult:
    model = BarFillModel(FillConfig(costs=CostProfile.uniform(rates)), Weekdays())
    return model.process_bar(start, V104, tuple(orders), fr, prev_bar_end=prev)


def swing(account: PaperAccount) -> FillBooks:
    return FillBooks(BookState(PaperAccount(cash=D(0))), BookState(account))


def got(result: BarResult) -> list[tuple[str, FillStatus, OutcomeReason | None, str | None]]:
    return [
        (o.order_id, o.status, o.reason, str(o.fill.quantity) if o.fill else None)
        for o in result.outcomes
    ]


def lots(account: PaperAccount) -> list[tuple[str, date, str]]:
    return [(lot.lot_id, lot.settle_date, str(lot.amount)) for lot in account.unsettled]


@pytest.mark.parametrize("session", [PRE, NIGHT, AFTER])
def test_premarket_sale_does_not_release_old_receivables_before_regular_open(
    session: MarketSession,
) -> None:

    old = UnsettledLot("old", DAY, D(1000))
    start = swing(
        PaperAccount(cash=D(0), unsettled=(old,), holdings=(Holding("SOXL", D(1), D(100)),))
    )
    sell = FillOrder("s1", "SOXL", Side.SELL, 1, D(100), book=Book.SWING, session_window=session)
    off = run(start, [sell], frame(session))

    assert got(off) == [("s1", FILLED, None, "1")]
    assert off.settlements == ()
    after_sale = off.books.state(Book.SWING).account
    assert str(after_sale.cash) == "0"
    new = fill_key("s1", T0 + MINUTE)
    assert lots(after_sale) == [("old", DAY, "1000"), (new, date(2026, 12, 4), "100")]

    regular = run(off.books, [], frame(REG, minute=1), prev=T0 + MINUTE)
    assert regular.settlements == (Settlement(Book.SWING, "old", D(1000)),)
    opened = regular.books.state(Book.SWING).account
    assert str(opened.cash) == "1000"
    assert lots(opened) == [(new, date(2026, 12, 4), "100")]


def test_regular_sale_does_not_release_its_own_receivable() -> None:

    start = swing(PaperAccount(cash=D(5), holdings=(Holding("SOXL", D(2), D(200)),)))
    sell = FillOrder("s1", "SOXL", Side.SELL, 2, D(100), book=Book.SWING, session_window=REG)
    result = run(start, [sell], frame(REG))
    assert result.settlements == ()
    account = result.books.state(Book.SWING).account
    assert (str(account.cash), lots(account)) == (
        "5",
        [(fill_key("s1", T0 + MINUTE), date(2026, 12, 4), "200")],
    )


STATE = StateRecord(
    release_id="r1", schema_id="s", schema_version=1, content={"n": 1}, sha256="a" * 64
)


@dataclass
class SwingSells:
    ledger: InMemoryLedger
    session: uuid.UUID
    seen: list[FillBooks] = field(default_factory=list[FillBooks])

    async def __call__(self, fr: BarFrame, books: FillBooks) -> None:
        self.seen.append(books)
        oid = new_id()
        order = NewOrder(
            oid,
            self.session,
            str(oid),
            "SOXL",
            Side.SELL,
            D(1),
            D(100),
            fr.session,
            fr.bar_start,
            book=Book.SWING,
        )
        await self.ledger.record_intent(order)
        for state, cause in (
            (OrderState.SENDING, EventCause.INTENT),
            (OrderState.ACCEPTED, EventCause.SEND_RESULT),
        ):
            await self.ledger.transition(oid, state, cause=cause, at=fr.bar_start)
        fill = FillRecord(
            new_id(),
            oid,
            f"paper:{fr.bar_end.isoformat()}",
            D(1),
            D(100),
            D(100),
            D(0),
            D(0),
            fr.bar_end,
            FillSource.BROKER,
            settle_date=fr.trading_day + timedelta(1),
        )
        await self.ledger.record_fill(fill, cause=EventCause.POLL)


def _evaluate(snapshot: StepSnapshot) -> Evaluation:
    del snapshot
    return Evaluation(intents=(), directives=BookDirectives(), state=STATE, fill_context={})


def _risk(*args: object) -> tuple[RiskVerdict, ...]:
    del args
    return ()


def _bar(day: date, session: MarketSession, minute: int) -> BarFrame:
    start = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=13) + MINUTE * minute
    bar = Bar("SOXL", start, start + MINUTE, day, session, D(100), D(100), D(100), D(100), D(9), 1)
    return BarFrame(start, start + MINUTE, day, session, (bar,))


def test_ledger_keeps_old_swing_lots_through_an_off_hours_sale() -> None:

    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = new_id()
        await ledger.record_transfer_in(
            session, "SOXL", D(5), cost=D(500), event_id=new_id(), at=T0, book=Book.SWING
        )
        stage = SwingSells(ledger, session)
        step = Step(ledger, session, fills=stage, evaluate=_evaluate, risk=_risk)
        await step.run(_bar(DAY, REG, 0), input_watermark=1)
        friday = DAY + timedelta(1)
        pre = await step.run(_bar(friday, PRE, 1), input_watermark=2)
        book = pre.snapshot.book(Book.SWING)
        assert (book.opening.cash, len(book.opening.lots)) == (0, 1)
        assert (book.closing.cash, [str(lot.amount) for lot in book.closing.lots]) == (
            0,
            ["100", "100"],
        )
        old, new = book.closing.lots
        assert (old.settle_date, new.settle_date) == (friday, friday + timedelta(1))
        regular = await step.run(_bar(friday, REG, 2), input_watermark=3)
        opening = regular.snapshot.book(Book.SWING).opening
        assert (str(opening.cash), [lot.lot_id for lot in opening.lots]) == ("100", [new.lot_id])
        assert str(stage.seen[-1].swing.account.cash) == "100"

    asyncio.run(scenario())


P251 = D("15.26018159083016613186091390")
C251 = D("30.55088354484199259598554962")
PDIV = D("14.01916146100330766619345145")
CDIV = D("70.16590311232155486929822450")
ULP = D("1E-26")


def clip_run(
    cash: Decimal, orders: list[tuple[str, int, Decimal]], funding: tuple[FundingLot, ...] | None
) -> BarResult:

    fr = frame(REG, prices=("20", "20", "10", "15"), volume="100000")
    fill_orders = [
        FillOrder(
            oid, "SOXL", Side.BUY, qty, price, book=Book.SWING, session_window=REG, funding=funding
        )
        for oid, qty, price in orders
    ]
    return run(swing(PaperAccount(cash=cash)), fill_orders, fr, rates=FEE10)


def fills(result: BarResult) -> list[tuple[str, str, str, str]]:
    return [
        (str(o.fill.quantity), str(o.fill.price), str(o.fill.amount), str(o.fill.fee))
        for o in result.outcomes
        if o.fill is not None
    ]


def test_clip_keeps_what_cash_over_unit_allows_and_the_broker_still_rejects_it() -> None:

    short = clip_run(C251, [("w1", 3, P251)], None)
    assert got(short) == [("w1", REJECTED, OutcomeReason.INSUFFICIENT_CASH, None)]
    assert short.books.state(Book.SWING).account.cash == C251

    enough = clip_run(C251 + ULP, [("w1", 3, P251)], None)
    assert got(enough) == [("w1", FILLED, OutcomeReason.CLIPPED, "2")]
    assert fills(enough) == [
        (
            "2",
            "15.26018159083016613186091390",
            "30.52036318166033226372182780",
            "0.03052036318166033226372182780",
        )
    ]
    assert str(enough.books.state(Book.SWING).account.cash) == "0E-26"


def test_clip_divides_the_cash_once_by_the_unit() -> None:

    short = clip_run(CDIV, [("w1", 7, PDIV)], None)
    assert got(short) == [("w1", REJECTED, OutcomeReason.INSUFFICIENT_CASH, None)]
    enough = clip_run(CDIV + ULP, [("w1", 7, PDIV)], None)
    assert fills(enough) == [
        (
            "5",
            "14.01916146100330766619345145",
            "70.09580730501653833096725725",
            "0.07009580730501653833096725725",
        )
    ]
    assert str(enough.books.state(Book.SWING).account.cash) == "0E-26"


def test_clip_deducts_quantity_times_unit_fee_included() -> None:

    unit = PDIV * D("1.001")
    cash = unit * 6 - D("0.01")
    assert str(cash) == "84.18908373478586584315786940"
    result = clip_run(cash, [("w1", 3, PDIV), ("w2", 3, PDIV)], None)
    assert got(result) == [
        ("w1", FILLED, None, "3"),
        ("w2", FILLED, OutcomeReason.CLIPPED, "2"),
    ]
    assert fills(result) == [
        (
            "3",
            "14.01916146100330766619345145",
            "42.05748438300992299858035435",
            "0.04205748438300992299858035435",
        ),
        (
            "2",
            "14.01916146100330766619345145",
            "28.03832292200661533238690290",
            "0.02803832292200661533238690290",
        ),
    ]
    assert str(result.books.state(Book.SWING).account.cash) == "14.02318062246431097385964490"


def test_funding_capacity_divides_each_lot_by_the_fee_inclusive_unit() -> None:

    lot = FundingLot(D("4.0"), D("56.10664584401323066477380580"))
    result = clip_run(D(1000), [("w1", 9, PDIV)], (lot,))
    assert got(result) == [("w1", FILLED, OutcomeReason.CLIPPED, "3")]
    assert str(result.books.state(Book.SWING).account.cash) == "957.9004581326070670784210653"


def test_clip_and_reject_ignore_the_callers_decimal_context() -> None:

    more = C251 + ULP
    with localcontext(Context(prec=12)):
        short = clip_run(C251, [("w1", 3, P251)], None)
        enough = clip_run(more, [("w1", 3, P251)], None)
        two = clip_run(D("84.18908373478586584315786940"), [("w1", 3, PDIV), ("w2", 3, PDIV)], None)
    assert got(short) == [("w1", REJECTED, OutcomeReason.INSUFFICIENT_CASH, None)]
    assert fills(enough)[0][2:] == (
        "30.52036318166033226372182780",
        "0.03052036318166033226372182780",
    )
    assert [o[3] for o in got(two)] == ["3", "2"]


def test_clip_floors_a_28_digit_quotient_a_shorter_context_would_round_up() -> None:

    price = D("19.45807302157368193036426212")
    with localcontext(Context(prec=12)):
        result = clip_run(D("38.95506218919051022458925276"), [("w1", 3, price)], None)
    assert got(result) == [("w1", FILLED, OutcomeReason.CLIPPED, "1")]
    assert fills(result)[0][2:] == (
        "19.45807302157368193036426212",
        "0.01945807302157368193036426212",
    )
    assert str(result.books.state(Book.SWING).account.cash) == "19.47753109459525461229462638"


def test_fee_is_price_times_quantity_then_times_the_rate() -> None:

    price = D("19.50699205755947090054749952")
    rates = CostRates(fee_bps=D(20), slippage_bps=D(0), spread_bps=D(0))
    fr = frame(REG, prices=("25", "25", "10", "15"), volume="100000")
    buy = FillOrder("w1", "SOXL", Side.BUY, 7, price, book=Book.SWING, session_window=REG)
    result = run(swing(PaperAccount(cash=D(1000))), [buy], fr, rates=rates)
    assert fills(result) == [
        (
            "7",
            "19.50699205755947090054749952",
            "136.5489444029162963038324966",
            "0.2730978888058325926076649932",
        )
    ]
    assert str(result.books.state(Book.SWING).account.cash) == "863.1779577082778711035598384"


def test_each_kept_swing_order_takes_its_shares_out_of_the_shared_capacity() -> None:

    rich = PaperAccount(cash=D(10_000))
    orders = [
        FillOrder("c1", "SOXL", Side.BUY, 6, D(100), book=Book.CORE, session_window=REG),
        FillOrder("w1", "SOXL", Side.BUY, 3, D(100), book=Book.SWING, session_window=REG),
        FillOrder("w2", "SOXL", Side.BUY, 3, D(100), book=Book.SWING, session_window=REG),
    ]
    result = run(FillBooks(BookState(rich), BookState(rich)), orders, frame(REG))
    assert got(result) == [
        ("c1", FILLED, None, "6"),
        ("w1", FILLED, None, "3"),
        ("w2", FILLED, OutcomeReason.CLIPPED, "1"),
    ]


def test_clip_unit_rounds_a_29th_digit_tie_half_even() -> None:

    price = D("17.95422058791589062762230500")
    result = clip_run(D("35.94434961700761303649985461"), [("w1", 9, price)], None)
    assert got(result) == [("w1", FILLED, OutcomeReason.CLIPPED, "2")]
    assert fills(result)[0][2:] == (
        "35.90844117583178125524461000",
        "0.03590844117583178125524461000",
    )
    assert str(result.books.state(Book.SWING).account.cash) == "0E-26"


def test_fill_amount_rounds_a_29th_digit_tie_half_even() -> None:

    price = D("17.95422058791589062762230125")
    result = clip_run(D(1000), [("w1", 9, price)], None)
    assert fills(result) == [
        (
            "9",
            "17.95422058791589062762230125",
            "161.5879852912430156486007112",
            "0.1615879852912430156486007112",
        )
    ]
    assert str(result.books.state(Book.SWING).account.cash) == "838.2504267234657413357506881"
