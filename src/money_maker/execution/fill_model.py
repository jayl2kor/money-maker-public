from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

from money_maker.core.calendar import Calendar
from money_maker.core.clock import ensure_utc
from money_maker.execution.fill_clip import clip_book
from money_maker.execution.fill_judge import BookJudge
from money_maker.execution.fill_types import (
    BarResult,
    FillConfig,
    FillOrder,
    FillStatus,
    OrderOutcome,
    Settlement,
    outcome,
)
from money_maker.execution.paper_books import FillBooks
from money_maker.matching.books import Book, BookPolicy, CapMode, validate_policies
from money_maker.matching.costs import CostRates
from money_maker.matching.market import BarFrame, MarketSession
from money_maker.matching.rules import OutcomeReason

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class BarFillModel:
    config: FillConfig
    calendar: Calendar

    def process_bar(
        self,
        books: FillBooks,
        policies: tuple[BookPolicy, ...],
        orders: tuple[FillOrder, ...],
        frame: BarFrame,
        *,
        prev_bar_end: datetime | None,
    ) -> BarResult:
        modes = {policy.book: policy.cap_mode for policy in validate_policies(policies)}
        current, settlements = _settle(books, frame)
        rates = self.config.costs.for_session(frame.session)
        gap = prev_bar_end is not None and frame.bar_start != ensure_utc(prev_bar_end)
        closed = tuple(_closed(o, frame, modes, gap=gap) for o in orders)
        live = tuple(o for o, done in zip(orders, closed, strict=True) if done is None)
        shared: dict[str, Decimal] = {}
        judged: list[OrderOutcome] = []
        for policy in policies:
            book_orders = tuple(o for o in live if o.book is policy.book)
            current, outcomes, used = self._run_book(
                current, policy, book_orders, frame=frame, rates=rates, shared=shared
            )
            judged.extend(outcomes)
            for symbol, quantity in used:
                shared[symbol] = shared.get(symbol, _ZERO) + quantity
        return BarResult(
            books=current.with_marks(frame.closes()),
            outcomes=(*judged, *(o for o in closed if o is not None)),
            settlements=settlements,
            rates=rates,
        )

    def _run_book(  # noqa: PLR0913
        self,
        books: FillBooks,
        policy: BookPolicy,
        orders: tuple[FillOrder, ...],
        *,
        frame: BarFrame,
        rates: CostRates,
        shared: dict[str, Decimal],
    ) -> tuple[FillBooks, tuple[OrderOutcome, ...], tuple[tuple[str, Decimal], ...]]:
        state = books.state(policy.book)
        clipped: frozenset[str] = frozenset()
        dropped: tuple[OrderOutcome, ...] = ()
        if policy.cap_mode is CapMode.CLIP:
            clip = clip_book(
                orders, state.account, policy=policy, frame=frame, rates=rates, shared_used=shared
            )
            orders, clipped, dropped = clip.orders, clip.clipped, clip.dropped
        judge = BookJudge(self.config, self.calendar, policy, frame, rates)
        result = judge.judge(state, orders)
        outcomes = tuple(
            replace(o, reason=OutcomeReason.CLIPPED)
            if o.order_id in clipped and o.status is FillStatus.FILLED
            else o
            for o in result.outcomes
        )
        return books.with_state(policy.book, result.state), (*outcomes, *dropped), result.used


def _settle(books: FillBooks, frame: BarFrame) -> tuple[FillBooks, tuple[Settlement, ...]]:

    if frame.session is not MarketSession.REGULAR:
        return books, ()
    settlements = tuple(
        Settlement(book, lot.lot_id, lot.amount)
        for book in Book
        for lot in books.state(book).account.due_lots(frame.trading_day)
    )
    return books.settle(frame.trading_day), settlements


def _closed(
    order: FillOrder, frame: BarFrame, modes: dict[Book, CapMode], *, gap: bool
) -> OrderOutcome | None:

    mode = modes.get(order.book)
    if mode is None or (order.funding is not None and mode is not CapMode.CLIP):
        return outcome(order, FillStatus.REJECTED, OutcomeReason.INVALID_BOOK)
    if gap:
        return outcome(order, FillStatus.DROPPED, OutcomeReason.GAP)
    if order.session_window is not frame.session:
        return outcome(order, FillStatus.DROPPED, OutcomeReason.EXPIRED)
    return None
