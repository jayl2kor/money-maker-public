from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from money_maker.execution.ledger import OrderKind, OrderRecord
from money_maker.execution.risk import (
    OrderIntent,
    RiskContext,
    RiskLimits,
    RiskVerdict,
    check_intent,
)
from money_maker.matching.books import Book
from money_maker.matching.market import BarFrame, Side
from money_maker.matching.snapshot import BookValues

_ZERO = Decimal(0)


class RiskGate(Protocol):
    def __call__(
        self,
        frame: BarFrame,
        intents: tuple[OrderIntent, ...],
        books: Mapping[Book, BookValues],
        flags: Mapping[Book, bool],
        pending: tuple[OrderRecord, ...],
        /,
    ) -> tuple[RiskVerdict, ...]: ...


@dataclass(frozen=True, slots=True)
class SessionFacts:
    now: datetime
    session_running: bool
    manual_stop: bool
    ledger_writable: bool
    open_case_symbols: frozenset[str]
    holdings_match: bool
    total_budget: Decimal
    remaining_budget: Decimal
    fee_bps: Decimal
    daily_loss: Decimal
    baseline_equity: Decimal | None
    orders_last_minute: int
    orders_today: int
    clip_books: frozenset[Book] = frozenset()


def reserved_sells(pending: tuple[OrderRecord, ...]) -> dict[tuple[Book, str], Decimal]:
    reserved: dict[tuple[Book, str], Decimal] = {}
    for order in pending:
        if order.kind is OrderKind.CREATE and order.side is Side.SELL and order.quantity:
            key = (order.book, order.symbol)
            reserved[key] = reserved.get(key, _ZERO) + order.quantity
    return reserved


@dataclass(frozen=True, slots=True)
class BookRiskGate:
    facts: Callable[[], SessionFacts]
    limits: RiskLimits = field(default_factory=RiskLimits)

    def __call__(
        self,
        frame: BarFrame,
        intents: tuple[OrderIntent, ...],
        books: Mapping[Book, BookValues],
        flags: Mapping[Book, bool],
        pending: tuple[OrderRecord, ...],
        /,
    ) -> tuple[RiskVerdict, ...]:
        facts = self.facts()
        closes = dict(frame.closes())
        reserved = reserved_sells(pending)
        context = _base(facts, frame)
        verdicts: list[RiskVerdict] = []
        for intent in intents:
            book = books[intent.book]
            key = (intent.book, intent.symbol)
            verdict = check_intent(
                intent,
                replace(
                    context,
                    last_close=closes.get(intent.symbol),
                    buying_power=book.buyable(reinvest_unsettled=flags[intent.book]),
                    sellable=book.quantity(intent.symbol),
                    reserved_sell=reserved.get(key, _ZERO),
                ),
                self.limits,
            )
            if verdict.passed:
                context = replace(
                    context,
                    orders_last_minute=context.orders_last_minute + 1,
                    orders_today=context.orders_today + 1,
                )
                if intent.side is Side.SELL:
                    reserved[key] = reserved.get(key, _ZERO) + intent.quantity
            verdicts.append(verdict)
        return tuple(verdicts)


def _base(facts: SessionFacts, frame: BarFrame) -> RiskContext:
    return RiskContext(
        now=facts.now,
        session_running=facts.session_running,
        manual_stop=facts.manual_stop,
        ledger_writable=facts.ledger_writable,
        last_bar_end=frame.bar_end,
        last_close=None,
        open_case_symbols=facts.open_case_symbols,
        holdings_match=facts.holdings_match,
        total_budget=facts.total_budget,
        remaining_budget=facts.remaining_budget,
        buying_power=_ZERO,
        sellable=_ZERO,
        reserved_sell=_ZERO,
        fee_bps=facts.fee_bps,
        daily_loss=facts.daily_loss,
        baseline_equity=facts.baseline_equity,
        orders_last_minute=facts.orders_last_minute,
        orders_today=facts.orders_today,
        clip_books=facts.clip_books,
    )
