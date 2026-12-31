import asyncio
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.clock import ManualClock
from money_maker.core.ids import new_id
from money_maker.execution.broker import OrderRequest, PlaceOutcome
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import FillConfig, FillStatus
from money_maker.execution.ledger import (
    USD,
    USD_UNSETTLED,
    EntryKind,
    EventCause,
    FillRecord,
    FillSource,
    NewOrder,
    OrderState,
)
from money_maker.execution.ledger_decisions import StateRecord
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.paper_broker import PaperBroker
from money_maker.execution.risk import OrderIntent
from money_maker.execution.risk_gate import BookRiskGate, SessionFacts
from money_maker.execution.step import Evaluation, Step, StepResult, StepSnapshot
from money_maker.matching.books import Book, BookDirectives, BookPolicy, BookTransfer, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
CENT = D("0.01")
T0 = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
DAYS = (date(2026, 12, 3), date(2026, 12, 4), date(2026, 12, 7))
MINUTES = 6
POLICIES = (
    BookPolicy(Book.CORE, CapMode.REJECT, None),
    BookPolicy(Book.SWING, CapMode.REJECT, None),
)
STATE = StateRecord(
    release_id="r1", schema_id="s", schema_version=1, content={"n": 1}, sha256="a" * 64
)


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


def frame(day: date, minute: int, price: Decimal, seq: int) -> BarFrame:
    start = T0 + timedelta(minutes=minute) + (day - DAYS[0])
    end = start + timedelta(minutes=1)
    bar = Bar(
        "SOXL",
        start,
        end,
        day,
        MarketSession.REGULAR,
        price,
        price,
        price,
        price,
        D(1_000_000),
        seq,
    )
    return BarFrame(start, end, day, MarketSession.REGULAR, (bar,))


@dataclass
class SeededStrategy:
    rng: random.Random

    def __call__(self, snapshot: StepSnapshot) -> Evaluation:
        (bar,) = snapshot.frame.bars
        flags = tuple((b, self.rng.random() < 0.5) for b in Book if self.rng.random() < 0.4)
        core_cash = snapshot.book(Book.CORE).closing.cash
        amount = (core_cash * D(self.rng.randint(0, 20)) / 100).quantize(CENT)
        transfers = (BookTransfer(Book.CORE, Book.SWING, amount),) if amount > 0 else ()
        intents: list[OrderIntent] = []
        for book in Book:
            held = int(snapshot.book(book).closing.quantity("SOXL"))
            if held and self.rng.random() < 0.5:
                qty = self.rng.randint(1, held)
                intents.append(self._intent(book, Side.SELL, qty, bar.close - D("0.3")))
            if self.rng.random() < 0.6:
                qty = self.rng.randint(1, 40)
                intents.append(self._intent(book, Side.BUY, qty, bar.close + D("0.3")))
        return Evaluation(tuple(intents), BookDirectives(flags, transfers), STATE)

    @staticmethod
    def _intent(book: Book, side: Side, qty: int, price: Decimal) -> OrderIntent:
        return OrderIntent(book, "SOXL", side, qty, price, MarketSession.REGULAR, tag="p")


@dataclass
class PaperStage:
    broker: PaperBroker
    ledger: InMemoryLedger
    session: uuid.UUID
    placed: dict[str, uuid.UUID] = field(default_factory=dict[str, uuid.UUID])
    keys: dict[str, str] = field(default_factory=dict[str, str])
    checked: int = 0

    async def __call__(self, fr: BarFrame, books: FillBooks) -> None:
        result = self.broker.on_bar(fr, books, POLICIES)

        for outcome in result.outcomes:
            if outcome.status is not FillStatus.FILLED:
                continue
            ex = (await self.broker.get_order(outcome.order_id)).execution
            assert ex.fill_key is not None
            assert ex.fill_key not in self.keys
            assert ex.average_price is not None
            assert ex.last_filled_at is not None
            fill = FillRecord(
                new_id(),
                self.placed[outcome.order_id],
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
            assert await self.ledger.record_fill(fill, cause=EventCause.POLL)
            self.keys[ex.fill_key] = str(fill.fill_id)
        await self._check(result.books)

    async def _check(self, books: FillBooks) -> None:
        for ledger in await self.ledger.book_ledgers(self.session):
            account = books.state(ledger.book).account
            assert ledger.cash == account.cash, ledger.book
            assert [(str(lot.lot_fill_id), lot.settle_date, lot.amount) for lot in ledger.lots] == [
                (self.keys.get(lot.lot_id, lot.lot_id), lot.settle_date, lot.amount)
                for lot in account.unsettled
                if lot.amount
            ], ledger.book
            assert sorted(
                (h.asset, h.quantity, h.cost_basis) for h in ledger.holdings if h.quantity
            ) == sorted((h.symbol, h.quantity, h.cost) for h in account.holdings if h.quantity), (
                ledger.book
            )
        self.checked += 1


async def place(stage: PaperStage, result: StepResult, at: datetime) -> int:
    sent = 0
    for seq, (intent, verdict) in enumerate(zip(result.intents, result.verdicts, strict=True), 1):
        if not verdict.passed:
            continue
        oid = new_id()
        await stage.ledger.record_intent(
            NewOrder(
                oid,
                stage.session,
                str(oid),
                intent.symbol,
                intent.side,
                D(intent.quantity),
                intent.limit_price,
                intent.session_window,
                at,
                decision_id=result.decision.decision_id,
                book=intent.book,
                tag=intent.tag,
                intent_seq=seq,
            )
        )
        await stage.ledger.transition(oid, OrderState.SENDING, cause=EventCause.INTENT, at=at)
        placed = await stage.broker.place(
            OrderRequest(
                str(oid),
                intent.symbol,
                intent.side,
                intent.quantity,
                intent.limit_price,
                book=intent.book,
                session_window=intent.session_window,
            )
        )
        if placed.outcome is not PlaceOutcome.ACCEPTED or placed.broker_order_id is None:
            await stage.ledger.transition(
                oid, OrderState.REJECTED, cause=EventCause.SEND_RESULT, at=at
            )
            continue
        await stage.ledger.transition(oid, OrderState.ACCEPTED, cause=EventCause.SEND_RESULT, at=at)
        stage.placed[placed.broker_order_id] = oid
        sent += 1
    return sent


async def run(seed: int) -> tuple[int, int, int, int]:
    rng = random.Random(seed)  # noqa: S311
    ledger, session = InMemoryLedger(), new_id()
    await ledger.record_transfer_in(session, USD, D(2_000), cost=None, event_id=new_id(), at=T0)
    await ledger.record_transfer_in(
        session, "SOXL", D(30), cost=D("301.17"), event_id=new_id(), at=T0
    )
    start = FillBooks(
        BookState(PaperAccount(D(2_000), holdings=(Holding("SOXL", D(30), D("301.17")),)))
    )
    rates = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(5))
    model = BarFillModel(FillConfig(costs=CostProfile.uniform(rates)), Weekdays())
    stage = PaperStage(PaperBroker(model, ManualClock(T0), start), ledger, session)
    now = [T0]
    facts = lambda: SessionFacts(  # noqa: E731
        now=now[0],
        session_running=True,
        manual_stop=False,
        ledger_writable=True,
        open_case_symbols=frozenset(),
        holdings_match=True,
        total_budget=D(1_000_000),
        remaining_budget=D(1_000_000),
        fee_bps=D(10),
        daily_loss=D(0),
        baseline_equity=D(1_000_000),
        orders_last_minute=0,
        orders_today=0,
    )
    step = Step(
        ledger, session, fills=stage, evaluate=SeededStrategy(rng), risk=BookRiskGate(facts)
    )
    seq, sent = 0, 0
    for day in DAYS:
        for minute in range(MINUTES):
            seq += 1
            fr = frame(day, minute, D(rng.randint(980, 1020)) / 100, seq)
            now[0] = fr.bar_end
            result = await step.run(fr, input_watermark=seq)
            sent += await place(stage, result, fr.bar_end)
    reinvest = sum(
        e.asset == USD_UNSETTLED and e.kind is EntryKind.FILL_BUY
        for e in await ledger.entries(session)
    )
    return stage.checked, sent, len(stage.keys), reinvest


@pytest.mark.parametrize("seed", range(12))
def test_paper_books_equal_the_ledger_every_minute(seed: int) -> None:
    checked, sent, filled, _ = asyncio.run(run(seed))
    assert checked == len(DAYS) * MINUTES
    assert sent > 0
    assert filled > 0


def test_the_seeds_exercise_reinvest_buys() -> None:
    assert sum(asyncio.run(run(seed))[3] for seed in range(12)) > 0
