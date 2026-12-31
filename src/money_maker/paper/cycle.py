import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from money_maker.core.clock import ensure_utc
from money_maker.execution.ledger import DuplicateEventError, Ledger, OrderRecord
from money_maker.execution.ledger_decisions import DecisionRecord
from money_maker.execution.risk import OrderIntent, RiskReason, RiskVerdict
from money_maker.execution.risk_gate import RiskGate
from money_maker.execution.send_guard import AccountSerial
from money_maker.execution.step import Evaluator, FillStage, Step, intent_from_json
from money_maker.matching.books import Book
from money_maker.matching.market import BarFrame
from money_maker.matching.snapshot import BookValues
from money_maker.replay.runner import Send, place_decision

__all__ = [
    "BundleMissingError",
    "MinuteAccount",
    "MinuteResult",
    "Outcome",
    "block_all",
    "resume_orders",
    "run_minute",
]


class BundleMissingError(LookupError):
    pass


class Outcome(StrEnum):
    DECIDED = "decided"
    DUPLICATE = "duplicate"
    HELD = "held"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class MinuteAccount:
    ledger: Ledger
    session_id: uuid.UUID
    fills: FillStage
    send: Send
    risk: RiskGate
    evaluator_for: Callable[[BarFrame], Evaluator]


@dataclass(frozen=True, slots=True)
class MinuteResult:
    outcome: Outcome
    bar_end: datetime
    intents: int = 0
    rejected: int = 0
    placed: int = 0


def block_all(
    _frame: BarFrame,
    intents: tuple[OrderIntent, ...],
    _books: Mapping[Book, BookValues],
    _flags: Mapping[Book, bool],
    _pending: tuple[OrderRecord, ...],
    /,
) -> tuple[RiskVerdict, ...]:

    return tuple(RiskVerdict(RiskReason.STALE_DATA) for _ in intents)


async def resume_orders(  # noqa: PLR0913
    ledger: Ledger,
    session_id: uuid.UUID,
    decision: DecisionRecord,
    send: Send | None,
    *,
    wall_clock: Callable[[], datetime] | None = None,
    serial: AccountSerial | None = None,
) -> int:

    intents = decision.intents
    results = decision.risk_result
    if not isinstance(intents, list) or not isinstance(results, list):
        return 0
    passed = [bool(r["passed"]) if isinstance(r, dict) else False for r in results]
    placed = await place_decision(
        ledger,
        session_id,
        decision,
        passed,
        [intent_from_json(i) for i in intents],
        send,
        wall_clock,
        serial,
    )
    return len(placed)


async def run_minute(  # noqa: PLR0913
    account: MinuteAccount,
    frame: BarFrame,
    *,
    watermark: int,
    stale: bool,
    may_place: Callable[[], Awaitable[bool]] | None = None,
    finish_orders: bool = True,
    wall_clock: Callable[[], datetime] | None = None,
    serial: AccountSerial | None = None,
) -> MinuteResult:

    bar_end = ensure_utc(frame.bar_end)
    last = await account.ledger.last_decision(account.session_id)
    if last is not None and last.bar_end >= bar_end:
        if last.bar_end == bar_end and finish_orders and not stale:
            if may_place is not None and not await may_place():
                return MinuteResult(Outcome.STOPPED, bar_end)
            _ = await resume_orders(
                account.ledger,
                account.session_id,
                last,
                account.send,
                wall_clock=wall_clock,
                serial=serial,
            )
        return MinuteResult(Outcome.DUPLICATE, bar_end)
    try:
        evaluate = account.evaluator_for(frame)
    except BundleMissingError:
        return MinuteResult(Outcome.HELD, bar_end)
    step = Step(
        account.ledger,
        account.session_id,
        account.fills,
        evaluate,
        block_all if stale else account.risk,
    )
    try:
        result = await step.run(frame, input_watermark=watermark)
    except DuplicateEventError:
        return MinuteResult(Outcome.DUPLICATE, bar_end)
    if may_place is not None and not await may_place():
        return MinuteResult(Outcome.STOPPED, bar_end, len(result.intents))
    placed = await place_decision(
        account.ledger,
        account.session_id,
        result.decision,
        tuple(v.passed for v in result.verdicts),
        result.intents,
        account.send,
        wall_clock,
        serial,
    )
    rejected = sum(1 for v in result.verdicts if not v.passed)
    return MinuteResult(Outcome.DECIDED, bar_end, len(result.intents), rejected, len(placed))
