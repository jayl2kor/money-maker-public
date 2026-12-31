import asyncio
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

from money_maker.core.clock import Clock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import (
    BrokerError,
    BrokerExecution,
    BrokerOrder,
    BrokerOrderNotFoundError,
    BrokerOrderStatus,
    FillBasis,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    PlaceResult,
    Position,
)
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import (
    BarResult,
    FillOrder,
    FillStatus,
    OrderOutcome,
    fill_key,
)
from money_maker.execution.paper_books import FillBooks
from money_maker.matching.books import Book, BookPolicy
from money_maker.matching.costs import BPS_DENOMINATOR
from money_maker.matching.market import BarFrame, Side
from money_maker.matching.rules import OutcomeReason

if TYPE_CHECKING:
    from datetime import datetime

DEFAULT_SYMBOLS = frozenset({"SOXL", "SOXS"})
EXPIRED = "expired"
_ZERO = Decimal(0)


class PlaceFault(StrEnum):
    UNKNOWN_ACCEPTED = "unknown_accepted"
    UNKNOWN_LOST = "unknown_lost"
    REJECTED = "rejected"
    NOT_SENT = "not_sent"


@dataclass(frozen=True, slots=True)
class PaperFaults:
    place: tuple[PlaceFault, ...] = ()
    fail_queries: bool = False
    delay_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class _PaperOrder:
    broker_order_id: str
    request: OrderRequest
    seq: int
    order: BrokerOrder
    bars_judged: int = 0


class PaperBroker:
    def __init__(  # noqa: PLR0913
        self,
        model: BarFillModel,
        clock: Clock,
        snapshot: FillBooks,
        *,
        symbols: frozenset[str] = DEFAULT_SYMBOLS,
        faults: PaperFaults | None = None,
        judgment_bars: int = 1,
    ) -> None:
        if judgment_bars < 1:
            msg = f"judgment_bars must be >= 1, got {judgment_bars}"
            raise InvalidValueError(msg)
        self._model = model
        self._snapshot = snapshot
        self._clock = clock
        self._symbols = symbols
        self._faults = faults or PaperFaults()
        self._pending_faults = list(self._faults.place)
        self._judgment_bars = judgment_bars
        self._orders: dict[str, _PaperOrder] = {}

        self._open: dict[str, None] = {}
        self._by_client: dict[str, tuple[OrderRequest, PlaceResult]] = {}
        self._seq = 0
        self._prev_bar_end: datetime | None = None

    async def place(self, request: OrderRequest) -> PlaceResult:
        if self._faults.delay_seconds > 0:
            await asyncio.sleep(self._faults.delay_seconds)
        known = self._by_client.get(request.client_order_id)
        if known is not None:
            if known[0] != request:
                return PlaceResult(PlaceOutcome.REJECTED, code="idempotency-key-conflict")
            return known[1]
        fault = self._pending_faults.pop(0) if self._pending_faults else None
        if fault is PlaceFault.UNKNOWN_LOST:
            return PlaceResult(PlaceOutcome.UNKNOWN, code="injected-unknown")
        if fault is PlaceFault.NOT_SENT:
            return PlaceResult(PlaceOutcome.NOT_SENT, code="injected-not-sent")
        if fault is PlaceFault.REJECTED:
            result = PlaceResult(PlaceOutcome.REJECTED, code="injected-rejected")
        else:
            result = self._accept(request)
        self._by_client[request.client_order_id] = (request, result)
        if fault is PlaceFault.UNKNOWN_ACCEPTED:
            return PlaceResult(PlaceOutcome.UNKNOWN, code="injected-unknown")
        return result

    async def cancel(self, broker_order_id: str) -> PlaceResult:
        stored = self._orders.get(broker_order_id)
        if stored is None:
            return PlaceResult(PlaceOutcome.REJECTED, code="order-not-found")
        if not stored.order.is_open:
            return PlaceResult(PlaceOutcome.REJECTED, code="not-cancelable")
        self._close(stored, BrokerOrderStatus.CANCELED, "canceled")

        return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id=self._next_id())

    async def get_order(self, broker_order_id: str) -> BrokerOrder:
        self._check_queries()
        stored = self._orders.get(broker_order_id)
        if stored is None:
            msg = f"paper order {broker_order_id!r} not found"
            raise BrokerOrderNotFoundError(msg)
        return stored.order

    async def list_orders(self, query: OrderQuery) -> tuple[BrokerOrder, ...]:
        self._check_queries()
        return tuple(
            stored.order
            for stored in sorted(self._orders.values(), key=lambda item: item.seq)
            if stored.order.is_open == query.open
            and (query.symbol is None or stored.order.symbol == query.symbol)
            and query.covers(stored.order.ordered_at)
        )

    async def positions(self) -> tuple[Position, ...]:
        self._check_queries()
        return tuple(
            Position(h.symbol, h.quantity, h.cost / h.quantity)
            for h in self._snapshot.combined().holdings
            if h.quantity
        )

    async def buying_power(self) -> Decimal:
        self._check_queries()
        cash = self._snapshot.buyable_cash()
        fee_factor = 1 + self._model.config.costs.max_fee_bps / BPS_DENOMINATOR
        reserved = sum(
            (
                o.quantity * (o.limit_price or _ZERO) * fee_factor
                for o in self._open_orders()
                if o.side is Side.BUY
            ),
            _ZERO,
        )
        return max(cash - reserved, _ZERO)

    async def sellable(self, symbol: str) -> Decimal:
        self._check_queries()
        reserved = sum(
            (o.quantity for o in self._open_orders() if o.side is Side.SELL and o.symbol == symbol),
            _ZERO,
        )
        return max(self._snapshot.combined().quantity(symbol) - reserved, _ZERO)

    def on_bar(
        self, frame: BarFrame, books: FillBooks, policies: tuple[BookPolicy, ...]
    ) -> BarResult:

        if self._prev_bar_end is not None and frame.bar_end <= self._prev_bar_end:
            msg = f"bar {frame.bar_end.isoformat()} does not advance past {self._prev_bar_end}"
            raise InvalidValueError(msg)
        pending = sorted((self._orders[k] for k in self._open), key=lambda s: s.seq)
        result = self._model.process_bar(
            books,
            policies,
            tuple(_fill_order(s) for s in pending),
            frame,
            prev_bar_end=self._prev_bar_end,
        )
        judged: dict[Book, int] = {}
        for outcome in result.outcomes:
            if outcome.status is FillStatus.FILLED:
                judged[outcome.book] = judged.get(outcome.book, 0) + 1
            seq = judged.get(outcome.book, 0)
            self._apply_outcome(self._orders[outcome.order_id], outcome, seq)
        self._snapshot = result.books
        self._prev_bar_end = frame.bar_end
        return result

    def _accept(self, request: OrderRequest) -> PlaceResult:
        code = self._validate(request)
        if code is not None:
            return PlaceResult(PlaceOutcome.REJECTED, code=code)
        broker_order_id = self._next_id()
        order = BrokerOrder(
            broker_order_id=broker_order_id,
            symbol=request.symbol,
            side=request.side,
            quantity=Decimal(request.quantity),
            limit_price=request.limit_price,
            status=BrokerOrderStatus.PENDING,
            ordered_at=self._clock.now(),
            execution=BrokerExecution(),
        )
        self._orders[broker_order_id] = _PaperOrder(broker_order_id, request, self._seq, order)
        self._open[broker_order_id] = None
        return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id=broker_order_id)

    def _validate(self, request: OrderRequest) -> str | None:
        if request.symbol not in self._symbols:
            return "invalid-symbol"
        if request.quantity < 1:
            return "invalid-quantity"
        try:
            _fill_order_from(request, "validation")
        except InvalidValueError:
            return "invalid-price"
        return None

    def _next_id(self) -> str:
        self._seq += 1
        return f"paper-{self._seq:08d}"

    def _open_orders(self) -> list[BrokerOrder]:
        return [self._orders[k].order for k in self._open]

    def _check_queries(self) -> None:
        if self._faults.fail_queries:
            msg = "injected paper query failure"
            raise BrokerError(msg)

    def _close(self, stored: _PaperOrder, status: BrokerOrderStatus, reason: str) -> None:
        order = replace(stored.order, status=status, close_reason=reason)
        self._orders[stored.broker_order_id] = replace(stored, order=order)
        self._open.pop(stored.broker_order_id, None)

    def _apply_outcome(self, stored: _PaperOrder, outcome: OrderOutcome, judge_seq: int) -> None:
        reason = outcome.reason.value if outcome.reason is not None else None
        if outcome.status is FillStatus.FILLED:
            self._record_fill(stored, outcome, judge_seq)
            if outcome.reason is OutcomeReason.CLIPPED:
                self._close(
                    self._orders[stored.broker_order_id],
                    BrokerOrderStatus.CANCELED,
                    OutcomeReason.CLIPPED.value,
                )
        elif outcome.status is FillStatus.REJECTED:
            self._close(stored, BrokerOrderStatus.REJECTED, reason or "rejected")
        elif outcome.status is FillStatus.DROPPED:
            self._close(stored, BrokerOrderStatus.CANCELED, reason or "dropped")
        elif stored.bars_judged + 1 >= self._judgment_bars:
            self._close(stored, BrokerOrderStatus.CANCELED, EXPIRED)
        else:
            self._orders[stored.broker_order_id] = replace(
                stored, bars_judged=stored.bars_judged + 1
            )

    def _record_fill(self, stored: _PaperOrder, outcome: OrderOutcome, judge_seq: int) -> None:
        fill = outcome.fill
        if fill is None:
            msg = f"filled outcome without a fill for {stored.broker_order_id}"
            raise InvalidValueError(msg)
        execution = BrokerExecution(
            filled_quantity=Decimal(fill.quantity),
            filled_amount=fill.amount,
            fee=fill.fee,
            tax=_ZERO,
            average_price=fill.price,
            settlement_date=fill.settle_date,
            last_filled_at=fill.filled_at,
            fill_key=fill_key(stored.broker_order_id, fill.bar_end),
            basis=FillBasis(fill.symbol, fill.bar_end, fill.ingest_seq, judge_seq),
        )
        order = replace(stored.order, status=BrokerOrderStatus.FILLED, execution=execution)
        self._orders[stored.broker_order_id] = replace(stored, order=order)
        self._open.pop(stored.broker_order_id, None)


def _fill_order(stored: _PaperOrder) -> FillOrder:
    return _fill_order_from(stored.request, stored.broker_order_id)


def _fill_order_from(request: OrderRequest, order_id: str) -> FillOrder:
    return FillOrder(
        order_id=order_id,
        symbol=request.symbol,
        side=request.side,
        quantity=request.quantity,
        limit_price=request.limit_price,
        stop_price=request.stop_price,
        book=request.book,
        session_window=request.session_window,
        tag=request.tag,
        level=request.level,
        levels=request.levels,
        intent_seq=request.intent_seq,
        funding=request.funding,
        min_notional=request.min_notional,
        min_price=request.min_price,
    )
