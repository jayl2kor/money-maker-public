import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.core.ids import new_id
from money_maker.execution.ledger import (
    USD,
    DuplicateEventError,
    EntryKind,
    EventCause,
    FillRecord,
    FillSource,
    NewOrder,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_decisions import StateRecord
from money_maker.execution.paper_books import FillBooks
from money_maker.execution.risk import OrderIntent, RiskReason, RiskVerdict
from money_maker.execution.risk_gate import BookRiskGate, SessionFacts
from money_maker.execution.step import Evaluation, Step, StepSnapshot
from money_maker.matching.books import Book, BookDirectives, BookTransfer
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.snapshot import BookValues
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
DAY = date(2026, 12, 3)
T0 = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
CORE, SWING = Book.CORE, Book.SWING
STATE = StateRecord(
    release_id="r1", schema_id="s", schema_version=1, content={"n": 1}, sha256="a" * 64
)


def frame(minute: int, day: date = DAY, session: MarketSession = MarketSession.REGULAR) -> BarFrame:
    start = T0 + MINUTE * minute + (day - DAY)
    bar = Bar("SOXL", start, start + MINUTE, day, session, D(10), D(10), D(10), D(10), D(1000), 1)
    return BarFrame(start, start + MINUTE, day, session, (bar,))


@dataclass
class SellOnce:
    ledger: InMemoryLedger
    session: uuid.UUID
    seen: list[FillBooks] = field(default_factory=list[FillBooks])
    sold: list[FillRecord] = field(default_factory=list[FillRecord])

    async def __call__(self, fr: BarFrame, books: FillBooks) -> None:
        self.seen.append(books)
        if len(self.seen) > 1:
            return
        oid = new_id()
        order = NewOrder(
            oid,
            self.session,
            str(oid),
            "SOXL",
            Side.SELL,
            D(2),
            D(10),
            MarketSession.REGULAR,
            fr.bar_start,
            book=CORE,
        )
        await self.ledger.record_intent(order)
        steps = (
            (OrderState.SENDING, EventCause.INTENT),
            (OrderState.ACCEPTED, EventCause.SEND_RESULT),
        )
        for state, cause in steps:
            await self.ledger.transition(oid, state, cause=cause, at=fr.bar_start)
        fill = FillRecord(
            new_id(),
            oid,
            f"paper-1:{fr.bar_end.isoformat()}",
            D(2),
            D(20),
            D(10),
            D(0),
            D(0),
            fr.bar_end,
            FillSource.BROKER,
            settle_date=DAY + timedelta(1),
        )
        await self.ledger.record_fill(fill, cause=EventCause.POLL)
        self.sold.append(fill)


def buy(book: Book, quantity: int = 1) -> OrderIntent:
    return OrderIntent(book, "SOXL", Side.BUY, quantity, D(10), MarketSession.REGULAR, tag="b")


@dataclass
class Strategy:
    directives: BookDirectives = field(default_factory=BookDirectives)
    intents: tuple[OrderIntent, ...] = (buy(SWING),)
    snapshots: list[StepSnapshot] = field(default_factory=list[StepSnapshot])

    def __call__(self, snapshot: StepSnapshot) -> Evaluation:
        self.snapshots.append(snapshot)
        return Evaluation(
            intents=self.intents,
            directives=self.directives,
            state=STATE,
            fill_context={"core": {"indicators": {"mode": "off"}, "daily": []}},
        )


def moving(amount: str, *, reinvest: bool = True) -> Strategy:
    transfers = (BookTransfer(CORE, SWING, D(amount)),) if D(amount) else ()
    return Strategy(BookDirectives(((CORE, reinvest),), transfers))


@dataclass
class Risk:
    books: list[Mapping[Book, BookValues]] = field(default_factory=list[Mapping[Book, BookValues]])
    flags: list[Mapping[Book, bool]] = field(default_factory=list[Mapping[Book, bool]])
    pending: list[tuple[OrderRecord, ...]] = field(default_factory=list[tuple[OrderRecord, ...]])

    def __call__(
        self,
        frame: BarFrame,
        intents: tuple[OrderIntent, ...],
        books: Mapping[Book, BookValues],
        flags: Mapping[Book, bool],
        pending: tuple[OrderRecord, ...],
    ) -> tuple[RiskVerdict, ...]:
        del frame
        self.books.append(books)
        self.flags.append(flags)
        self.pending.append(pending)
        return tuple(
            RiskVerdict(
                None if books[i.book].cash >= i.quantity * D(10) else RiskReason.BUYING_POWER
            )
            for i in intents
        )


async def funded(ledger: InMemoryLedger, usd: str = "100") -> uuid.UUID:
    session = new_id()
    if D(usd):
        await ledger.record_transfer_in(session, USD, D(usd), cost=None, event_id=new_id(), at=T0)
    await ledger.record_transfer_in(session, "SOXL", D(5), cost=D(50), event_id=new_id(), at=T0)
    return session


def test_evaluate_gets_opening_and_closing_and_risk_gets_the_cash_after_transfers() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        fills, strategy, risk = SellOnce(ledger, session), moving("30"), Risk()
        step = Step(ledger, session, fills=fills, evaluate=strategy, risk=risk)
        result = await step.run(frame(0), input_watermark=7)

        (given,) = strategy.snapshots
        assert given is result.snapshot
        core, swing = given.book(CORE), given.book(SWING)
        assert (core.opening.cash, core.opening.lots, core.opening.quantity("SOXL")) == (
            D(100),
            (),
            D(5),
        )
        (sold,) = fills.sold
        assert core.closing.quantity("SOXL") == D(3)
        assert [(lot.lot_id, lot.amount, lot.settle_date) for lot in core.closing.lots] == [
            (str(sold.fill_id), D(20), DAY + timedelta(1))
        ]
        assert [f.fill_id for f in core.fills] == [sold.fill_id]
        assert swing.fills == ()

        assert (core.closing.cash, swing.closing.cash) == (D(100), D(0))
        assert {b: v.cash for b, v in risk.books[0].items()} == {CORE: D(70), SWING: D(30)}
        assert risk.flags[0] == {CORE: True, SWING: False}
        assert (core.reinvest_unsettled, swing.reinvest_unsettled) == (False, False)
        (seen,) = fills.seen
        assert (seen.core.account.cash, seen.core.account.quantity("SOXL")) == (D(100), D(5))
        assert result.verdicts == (RiskVerdict(),)
        assert result.intents == strategy.intents

    asyncio.run(scenario())


def test_decision_state_and_transfer_are_one_write() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        step = Step(
            ledger, session, fills=SellOnce(ledger, session), evaluate=moving("10"), risk=Risk()
        )
        result = await step.run(frame(0), input_watermark=7)
        (decision,) = await ledger.decisions(session)
        assert decision == result.decision
        assert decision.risk_result == [
            {"intent": 1, "book": "swing", "passed": True, "reason": None}
        ]
        assert decision.intents == [
            {
                "book": "swing",
                "symbol": "SOXL",
                "side": "buy",
                "quantity": 1,
                "limit_price": "10",
                "stop_price": None,
                "session_window": "regular",
                "tag": "b",
                "level": None,
                "levels": None,
                "intent_seq": None,
                "funding": None,
                "min_notional": None,
                "min_price": None,
            }
        ]
        assert (decision.input_watermark, decision.new_state_sha256) == (7, STATE.sha256)
        assert decision.decision_id == uuid.uuid5(session, (T0 + MINUTE).isoformat())
        assert await ledger.latest_state(session) == STATE
        transfer = [e for e in await ledger.entries(session) if e.kind is EntryKind.BOOK_TRANSFER]
        assert [(e.book, e.quantity_delta, e.decision_id) for e in transfer] == [
            (CORE, D(-10), decision.decision_id),
            (SWING, D(10), decision.decision_id),
        ]
        assert result.through_seq == len(await ledger.entries(session)) == transfer[-1].seq
        assert (await ledger.book_ledger(session, CORE)).reinvest_unsettled is True

    asyncio.run(scenario())


def test_each_decision_names_the_state_it_started_from() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        states = iter([replace(STATE, sha256=c * 64) for c in "abc"])
        fixed = Strategy()

        def evaluate(snapshot: StepSnapshot) -> Evaluation:
            return replace(fixed(snapshot), state=next(states))

        step = Step(
            ledger, session, fills=SellOnce(ledger, session), evaluate=evaluate, risk=Risk()
        )
        for minute in range(3):
            await step.run(frame(minute), input_watermark=minute + 1)
        linked = [
            (d.prev_state_sha256, d.new_state_sha256) for d in await ledger.decisions(session)
        ]
        a, b, c = ("a" * 64, "b" * 64, "c" * 64)
        assert linked == [(None, a), (a, b), (b, c)]

    asyncio.run(scenario())


def test_risk_rejection_still_saves_the_state() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        step = Step(
            ledger, session, fills=SellOnce(ledger, session), evaluate=Strategy(), risk=Risk()
        )
        result = await step.run(frame(0), input_watermark=1)
        assert result.verdicts == (RiskVerdict(RiskReason.BUYING_POWER),)
        assert result.decision.risk_result == [
            {"intent": 1, "book": "swing", "passed": False, "reason": "buying_power"}
        ]
        assert await ledger.latest_state(session) == STATE

    asyncio.run(scenario())


def test_a_refused_transfer_writes_nothing() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        step = Step(
            ledger, session, fills=SellOnce(ledger, session), evaluate=moving("101"), risk=Risk()
        )
        with pytest.raises(InvalidValueError):
            await step.run(frame(0), input_watermark=1)
        assert await ledger.decisions(session) == ()
        assert await ledger.latest_state(session) is None
        assert all(e.kind is not EntryKind.BOOK_TRANSFER for e in await ledger.entries(session))

    asyncio.run(scenario())


def test_lots_settle_on_the_first_regular_bar_of_their_day() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        fills = SellOnce(ledger, session)
        step = Step(ledger, session, fills=fills, evaluate=Strategy(), risk=Risk())
        await step.run(frame(0), input_watermark=1)
        (sold,) = fills.sold
        assert [lot.lot_id for lot in fills.seen[-1].core.account.unsettled] == []
        next_day = DAY + timedelta(1)
        premarket = await step.run(frame(0, next_day, MarketSession.PRE), input_watermark=2)
        assert [lot.lot_id for lot in fills.seen[-1].core.account.unsettled] == [str(sold.fill_id)]
        assert [lot.amount for lot in premarket.snapshot.book(CORE).opening.lots] == [D(20)]
        regular = await step.run(frame(1, next_day), input_watermark=3)
        opening = regular.snapshot.book(CORE).opening
        assert (opening.cash, opening.lots) == (D(120), ())
        assert fills.seen[-1].core.account.cash == D(120)
        assert regular.snapshot.book(CORE).fills == ()

    asyncio.run(scenario())


def test_retrying_a_minute_is_refused_whole() -> None:
    async def scenario() -> None:
        ledger = InMemoryLedger()
        session = await funded(ledger)
        fills = SellOnce(ledger, session)
        step = Step(ledger, session, fills=fills, evaluate=moving("5"), risk=Risk())
        await step.run(frame(0), input_watermark=1)
        before = await ledger.entries(session)
        with pytest.raises(DuplicateEventError):
            await step.run(frame(0), input_watermark=1)
        assert await ledger.entries(session) == before
        assert len(await ledger.decisions(session)) == 1

    asyncio.run(scenario())


FACTS = SessionFacts(
    now=T0 + 2 * MINUTE,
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


@pytest.mark.parametrize(("reinvest", "expected"), [(True, None), (False, RiskReason.BUYING_POWER)])
def test_a_decision_turning_reinvest_on_lets_a_reinvest_buy_pass_check_8(
    reinvest: bool, expected: RiskReason | None
) -> None:
    async def scenario() -> tuple[RiskVerdict, ...]:
        ledger = InMemoryLedger()
        session = await funded(ledger, usd="0")
        strategy = Strategy(BookDirectives(((CORE, reinvest),)), (buy(CORE),))
        step = Step(
            ledger,
            session,
            fills=SellOnce(ledger, session),
            evaluate=strategy,
            risk=BookRiskGate(lambda: FACTS),
        )
        return (await step.run(frame(1), input_watermark=1)).verdicts

    assert asyncio.run(scenario()) == (RiskVerdict(expected),)
