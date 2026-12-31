import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

from money_maker.core.ids import new_id
from money_maker.core.numbers import DECIMAL_CONTEXT
from money_maker.execution.broker import FillBasis
from money_maker.execution.ledger import (
    USD,
    EventCause,
    FillRecord,
    FillSource,
    NewOrder,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_decisions import StateRecord
from money_maker.execution.paper_books import FillBooks
from money_maker.execution.risk import OrderIntent, RiskVerdict
from money_maker.execution.step import Evaluation, Step, StepResult, StepSnapshot
from money_maker.matching.books import Book, BookDirectives, BookTransfer
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.snapshot import BookValues, book_equity, combined_equity
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
DAY1, DAY2 = date(2026, 12, 2), date(2026, 12, 3)
MINUTE = timedelta(minutes=1)
CORE, SWING = Book.CORE, Book.SWING
STATE = StateRecord(release_id="r1", schema_id="s", schema_version=1, content={}, sha256="a" * 64)
PRICE = "117.9982365616962871995190584"
CLOSES = {"SOXL": "70.82", "SOXS": "21.250"}


Planned = tuple[Book, Side, str, str, str, str, date | None]
FILLS: dict[date, tuple[Planned, ...]] = {
    DAY1: (
        (CORE, Side.SELL, "SOXL", "1", PRICE, "0.1179982365616962871995190584", DAY2),
        (
            CORE,
            Side.SELL,
            "SOXL",
            "1",
            "70.44260506990798016967106992",
            "0.07044260506990798016967106992",
            date(2026, 12, 4),
        ),
        (
            CORE,
            Side.SELL,
            "SOXL",
            "1",
            "70.76811732060011312704937205",
            "0.07076811732060011312704937205",
            date(2026, 12, 4),
        ),
        (SWING, Side.SELL, "SOXS", "1", "20.5", "0.0205", DAY2),
        (SWING, Side.SELL, "SOXS", "1", "20.75", "0.02075", date(2026, 12, 4)),
    ),
    DAY2: (
        (CORE, Side.BUY, "SOXS", "40", "21.255", "0.85020", None),
        (SWING, Side.BUY, "SOXS", "1", "21.255", "0.021255", None),
    ),
}


def frame(day: date) -> BarFrame:
    start = datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=14, minutes=30)
    bars = tuple(
        Bar(
            s,
            start,
            start + MINUTE,
            day,
            MarketSession.REGULAR,
            D(p),
            D(p),
            D(p),
            D(p),
            D(10_000),
            1,
        )
        for s, p in CLOSES.items()
    )
    return BarFrame(start, start + MINUTE, day, MarketSession.REGULAR, bars)


@dataclass
class PlannedFills:
    ledger: InMemoryLedger
    session: uuid.UUID

    async def __call__(self, fr: BarFrame, books: FillBooks) -> None:
        del books
        for n, (book, side, symbol, qty, price, fee, settle) in enumerate(
            FILLS.get(fr.trading_day, ()), start=1
        ):
            oid = new_id()
            await self.ledger.record_intent(
                NewOrder(
                    oid,
                    self.session,
                    str(oid),
                    symbol,
                    side,
                    D(qty),
                    D(price),
                    MarketSession.REGULAR,
                    fr.bar_start,
                    book=book,
                )
            )
            for state, cause in (
                (OrderState.SENDING, EventCause.INTENT),
                (OrderState.ACCEPTED, EventCause.SEND_RESULT),
            ):
                await self.ledger.transition(oid, state, cause=cause, at=fr.bar_start)
            with localcontext(DECIMAL_CONTEXT):
                amount = D(price) * D(qty)
            fill = FillRecord(
                new_id(),
                oid,
                f"k{n}",
                D(qty),
                amount,
                D(price),
                D(fee),
                D(0),
                fr.bar_end,
                FillSource.PAPER,
                FillBasis(symbol, fr.bar_end, 1, n),
                settle_date=settle,
            )
            assert await self.ledger.record_fill(fill, cause=EventCause.POLL)


@dataclass
class Decide:
    def __call__(self, snapshot: StepSnapshot) -> Evaluation:
        moves = snapshot.frame.trading_day == DAY1
        transfers = (BookTransfer(CORE, SWING, D("1000.000")),) if moves else ()
        return Evaluation((), BookDirectives(transfers=transfers), STATE)


def passes(
    frame: BarFrame,
    intents: tuple[OrderIntent, ...],
    books: Mapping[Book, BookValues],
    flags: Mapping[Book, bool],
    pending: tuple[OrderRecord, ...],
) -> tuple[RiskVerdict, ...]:
    del frame, books, flags, pending
    return tuple(RiskVerdict() for _ in intents)


def second_minute() -> StepResult:
    async def scenario() -> StepResult:
        ledger, session = InMemoryLedger(), new_id()
        at = frame(DAY1).bar_start
        await ledger.record_transfer_in(
            session, USD, D("9000.00"), cost=None, event_id=new_id(), at=at
        )
        await ledger.record_transfer_in(
            session, "SOXL", D(5), cost=D("350.5"), event_id=new_id(), at=at
        )
        await ledger.record_transfer_in(
            session, "SOXS", D(4), cost=D("80"), event_id=new_id(), at=at, book=SWING
        )
        step = Step(
            ledger, session, fills=PlannedFills(ledger, session), evaluate=Decide(), risk=passes
        )
        await step.run(frame(DAY1), input_watermark=1)
        return await step.run(frame(DAY2), input_watermark=2)

    return asyncio.run(scenario())


def closes() -> dict[str, Decimal]:
    return {s: D(p) for s, p in CLOSES.items()}


@dataclass(frozen=True)
class Original:
    core_cash: Decimal
    core_lots: tuple[Decimal, ...]
    swing_cash: Decimal
    swing_lots: tuple[Decimal, ...]
    core_eq: Decimal
    swing_eq: Decimal


def original() -> Original:

    with localcontext(DECIMAL_CONTEXT):

        def lot(price: str, fee: str) -> Decimal:
            return D(price) * D(1) - D(fee)

        settled_core = lot(PRICE, "0.1179982365616962871995190584")
        core_lots = (
            lot("70.44260506990798016967106992", "0.07044260506990798016967106992"),
            lot("70.76811732060011312704937205", "0.07076811732060011312704937205"),
        )
        settled_swing, swing_lots = lot("20.5", "0.0205"), (lot("20.75", "0.02075"),)
        core_cash = D("9000.00") - D("1000.000")
        swing_cash = D(0) + D("1000.000")
        core_cash += sum([settled_core])
        swing_cash += sum([settled_swing])
        core_cash -= D("21.255") * D(40) + D("0.85020")
        marks = closes()

        def equity(cash: Decimal, lots: tuple[Decimal, ...], soxl: int, soxs: int) -> Decimal:
            held = [(q, marks[s]) for s, q in (("SOXL", soxl), ("SOXS", soxs)) if q]

            return cash + sum(lots, D(0)) + D(0) + sum(D(q) * c for q, c in held)

        return Original(
            core_cash,
            core_lots,
            swing_cash,
            swing_lots,
            equity(core_cash, core_lots, 2, 40),
            equity(swing_cash, swing_lots, 0, 2),
        )


def test_the_snapshot_parts_keep_the_ledgers_notation() -> None:
    snapshot = second_minute().snapshot
    core, swing = snapshot.book(CORE).closing, snapshot.book(SWING).opening
    want = original()
    assert str(core.cash) == str(want.core_cash) == "7266.830038325134590912319539"
    assert (
        [str(lot.amount) for lot in core.lots]
        == [str(v) for v in want.core_lots]
        == [
            "70.37216246483807218950139885",
            "70.69734920327951301392232268",
        ]
    )
    assert [(h.symbol, str(h.quantity)) for h in core.holdings] == [("SOXL", "2"), ("SOXS", "40")]
    assert str(swing.cash) == str(want.swing_cash) == "1020.4795"
    assert [str(lot.amount) for lot in swing.lots] == [str(v) for v in want.swing_lots]
    assert [str(lot.amount) for lot in swing.lots] == ["20.72925"]
    assert [(h.symbol, str(h.quantity)) for h in swing.holdings] == [("SOXS", "2")]
    closing = snapshot.book(SWING).closing
    assert (str(closing.cash), str(closing.quantity("SOXS"))) == ("999.203245", "3")


def test_total_is_exact_from_the_ledger_snapshot() -> None:

    snapshot = second_minute().snapshot
    core, swing = snapshot.book(CORE).closing, snapshot.book(SWING).opening
    want = original()
    cash, (lot1, lot2) = want.core_cash, want.core_lots
    with localcontext(DECIMAL_CONTEXT):
        core_eq, swing_eq = book_equity(core, closes()), book_equity(swing, closes())
        total = core_eq + swing_eq
        legs = (D(0) + D(2) * D("70.82")) + D(40) * D("21.250")
        one_by_one = (((cash + lot1) + lot2) + D(0)) + legs
        cash_last = ((legs + ((D(0) + lot1) + lot2)) + D(0)) + cash
        expected = want.core_eq + want.swing_eq
    assert str(core_eq) == str(want.core_eq) == "8399.539549993252176115743260"
    assert str(one_by_one) == str(cash_last) == "8399.539549993252176115743261"
    assert str(swing_eq) == str(want.swing_eq) == "1083.70875"
    assert str(total) == str(expected) == "9483.248299993252176115743260"


def test_combined_equity_of_the_closing_books_is_exact() -> None:

    snapshot = second_minute().snapshot
    want = original()
    with localcontext(DECIMAL_CONTEXT):
        nav = combined_equity([b.closing for b in snapshot.books], closes())
        swing_cash = want.swing_cash - (D("21.255") * D(1) + D("0.021255"))
        cash = want.core_cash + swing_cash
        lots = sum((*want.core_lots, *want.swing_lots), D(0))
        legs = (D(0) + D(2) * D("70.82")) + D(43) * D("21.250")
        by_hand = ((cash + lots) + (D(0) - D(0))) + legs
    assert str(nav) == str(by_hand) == "9483.222044993252176115743260"
