import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import PlaceResult
from money_maker.execution.ledger import (
    USD,
    EventCause,
    Ledger,
    NewOrder,
    OrderNotFoundError,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_decisions import DecisionRecord
from money_maker.execution.risk import OrderIntent
from money_maker.execution.risk_gate import RiskGate
from money_maker.execution.send_guard import SENT as SENT  # noqa: PLC0414
from money_maker.execution.send_guard import AccountSerial, PendingWrites, send_and_record
from money_maker.execution.step import Evaluator, FillStage, Step, StepResult
from money_maker.matching.books import Book
from money_maker.matching.market import Bar, BarFrame
from money_maker.strategy.contracts.books import SESSION_WINDOWS
from money_maker.strategy.contracts.evaluation import BundleSource, FrameSource
from money_maker.strategy.contracts.market import Frame
from money_maker.strategy.contracts.session import Session
from money_maker.strategy.sessions import market_session

MINUTE: Final = timedelta(minutes=1)
INGEST_SEQ: Final = 0
SEED_EVENT: Final = "seed:core"
SEED_MEMO: Final = "replay capital"

type Send = Callable[[NewOrder], Awaitable[PlaceResult]]
type Observe = Callable[[StepResult], None]
type Watermark = Callable[[Frame, int], int]


async def seed(
    ledger: Ledger,
    session_id: uuid.UUID,
    capital: Decimal,
    at: datetime,
    *,
    memo: str = SEED_MEMO,
) -> None:

    if capital <= 0:
        msg = f"the initial capital must be positive, got {capital}"
        raise InvalidValueError(msg)
    await ledger.record_transfer_in(
        session_id,
        USD,
        capital,
        cost=None,
        event_id=uuid.uuid5(session_id, SEED_EVENT),
        at=at,
        memo=memo,
        book=Book.CORE,
    )


def bar_frame(frame: Frame, session: Session) -> BarFrame:

    phase = SESSION_WINDOWS[market_session(session, frame.at)]
    bars = tuple(
        Bar(
            candle.symbol,
            candle.opened_at,
            candle.at,
            frame.day,
            phase,
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            candle.volume,
            INGEST_SEQ,
        )
        for candle in (frame.soxl, frame.soxs)
    )
    return BarFrame(frame.at - MINUTE, frame.at, frame.day, phase, bars)


def order_id(session_id: uuid.UUID, at: datetime, n: int) -> uuid.UUID:

    return uuid.uuid5(session_id, f"order:{at.isoformat()}:{n}")


async def place(
    ledger: Ledger, session_id: uuid.UUID, result: StepResult, send: Send | None = None
) -> tuple[uuid.UUID, ...]:

    return await place_decision(
        ledger,
        session_id,
        result.decision,
        tuple(v.passed for v in result.verdicts),
        result.intents,
        send,
    )


async def _existing(ledger: Ledger, placed_id: uuid.UUID) -> OrderRecord | None:
    try:
        return await ledger.get_order(placed_id)
    except OrderNotFoundError:
        return None


async def place_decision(  # noqa: PLR0913, PLR0917
    ledger: Ledger,
    session_id: uuid.UUID,
    decision: DecisionRecord,
    passed: Sequence[bool],
    intents: Sequence[OrderIntent],
    send: Send | None = None,
    wall_clock: Callable[[], datetime] | None = None,
    serial: AccountSerial | None = None,
) -> tuple[uuid.UUID, ...]:

    if serial is None:
        return await _place_all(ledger, session_id, decision, passed, intents, send, wall_clock)
    async with serial:
        return await _place_all(
            ledger, session_id, decision, passed, intents, send, wall_clock, serial.writes
        )


async def _place_all(  # noqa: PLR0913, PLR0917
    ledger: Ledger,
    session_id: uuid.UUID,
    decision: DecisionRecord,
    passed: Sequence[bool],
    intents: Sequence[OrderIntent],
    send: Send | None,
    wall_clock: Callable[[], datetime] | None,
    writes: PendingWrites | None = None,
) -> tuple[uuid.UUID, ...]:
    at = decision.bar_end
    placed: list[uuid.UUID] = []
    for n, (intent, ok) in enumerate(zip(intents, passed, strict=True), 1):
        if not ok:
            continue
        placed_id = order_id(session_id, at, n)
        found = await _existing(ledger, placed_id)
        if found is not None and found.state is not OrderState.INTENDED:
            if found.state is OrderState.ACCEPTED:
                placed.append(placed_id)
            continue
        order = NewOrder(
            placed_id,
            session_id,
            str(placed_id),
            intent.symbol,
            intent.side,
            Decimal(intent.quantity),
            intent.limit_price,
            intent.session_window,
            at,
            expires_at=at + MINUTE,
            decision_id=decision.decision_id,
            stop_price=intent.stop_price,
            book=intent.book,
            tag=intent.tag,
            level=intent.level,
            levels=intent.levels,
            intent_seq=intent.intent_seq,
            funding=intent.funding,
            min_notional=intent.min_notional,
            min_price=intent.min_price,
        )
        if found is None:
            await ledger.record_intent(order)
        sending_at = wall_clock() if wall_clock is not None else at
        await ledger.transition(
            placed_id, OrderState.SENDING, cause=EventCause.INTENT, at=sending_at
        )
        if send is None:
            state = OrderState.ACCEPTED
            await ledger.transition(placed_id, state, cause=EventCause.SEND_RESULT, at=at)
        else:
            state = await send_and_record(
                ledger,
                placed_id,
                lambda o=order: send(o),
                at=wall_clock() if wall_clock is not None else at,
                writes=writes,
            )
        if state is OrderState.ACCEPTED:
            placed.append(placed_id)
    return tuple(placed)


def minute_number(_frame: Frame, n: int) -> int:

    return n


@dataclass(frozen=True, slots=True)
class RunDay:
    day: date
    minutes: int
    first: datetime
    last: datetime
    intents: int
    rejected: int


@dataclass(frozen=True, slots=True)
class ReplayRun:
    days: tuple[RunDay, ...]

    @property
    def minutes(self) -> int:
        return sum(d.minutes for d in self.days)

    @property
    def last_bar_end(self) -> datetime | None:
        return self.days[-1].last if self.days else None

    @property
    def intents(self) -> int:
        return sum(d.intents for d in self.days)

    @property
    def rejected(self) -> int:
        return sum(d.rejected for d in self.days)


@dataclass(slots=True)
class ReplayRunner:
    ledger: Ledger
    session_id: uuid.UUID
    fills: FillStage
    risk: RiskGate
    capital: Decimal
    send: Send | None = None
    observe: Observe | None = None
    watermark: Watermark = minute_number
    seed_memo: str = SEED_MEMO
    minute: int = 0
    last_watermark: int | None = None
    ran: list[RunDay] = field(default_factory=list[RunDay])

    async def day(
        self, evaluator: Evaluator, session: Session, day: date, frames: Sequence[Frame]
    ) -> RunDay:

        if not frames:
            msg = f"replay day {day.isoformat()} has no paired minute"
            raise InvalidValueError(msg)
        stray = next((f for f in frames if f.day != day), None)
        if stray is not None:
            msg = f"replay day {day.isoformat()} has a frame of {stray.day.isoformat()}"
            raise InvalidValueError(msg)
        if self.minute == 0:
            at = frames[0].at - MINUTE
            await seed(self.ledger, self.session_id, self.capital, at, memo=self.seed_memo)
        step = Step(self.ledger, self.session_id, self.fills, evaluator, self.risk)
        intents = rejected = 0
        for frame in frames:
            self.minute += 1
            watermark = self.watermark(frame, self.minute)
            if self.last_watermark is not None and watermark < self.last_watermark:
                msg = (
                    f"input watermark {watermark} at {frame.at.isoformat()}"
                    f" goes back from {self.last_watermark}"
                )
                raise InvalidValueError(msg)
            self.last_watermark = watermark
            result = await step.run(bar_frame(frame, session), input_watermark=watermark)
            _ = await place(self.ledger, self.session_id, result, self.send)
            intents += len(result.intents)
            rejected += sum(1 for v in result.verdicts if not v.passed)
            if self.observe is not None:
                self.observe(result)
        found = RunDay(day, len(frames), frames[0].at, frames[-1].at, intents, rejected)
        self.ran.append(found)
        return found

    async def run(
        self,
        evaluator: Evaluator,
        bundles: BundleSource,
        frames: FrameSource,
        days: Iterable[date],
    ) -> ReplayRun:

        for day in days:
            bundle = bundles.bundle(day)
            if bundle.day != day:
                msg = f"the bundle of {day.isoformat()} is {bundle.day.isoformat()}'s"
                raise InvalidValueError(msg)
            _ = await self.day(evaluator, bundle.session, day, frames.frames(bundle))
        return self.result()

    def result(self) -> ReplayRun:
        return ReplayRun(tuple(self.ran))
