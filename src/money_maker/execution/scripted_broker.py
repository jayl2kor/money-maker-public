import asyncio
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from typing import Final

from money_maker.core.clock import Clock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import (
    BrokerExecution,
    BrokerOrder,
    BrokerOrderNotFoundError,
    BrokerOrderStatus,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    PlaceResult,
    Position,
)
from money_maker.matching.market import Side

DEFAULT_SYMBOLS: Final = frozenset({"SOXL", "SOXS"})
_ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class WriteStep:
    outcome: PlaceOutcome
    code: str
    delay_seconds: float = 0.0
    stored: bool = False

    def __post_init__(self) -> None:
        if self.outcome is PlaceOutcome.ACCEPTED:
            raise InvalidValueError("a step scripts a fault; an accepted call needs no step")
        if self.stored and self.outcome is not PlaceOutcome.UNKNOWN:
            raise InvalidValueError("only an unknown result can be stored")


UNKNOWN_LOST: Final = WriteStep(PlaceOutcome.UNKNOWN, "injected-unknown")
UNKNOWN_STORED: Final = WriteStep(PlaceOutcome.UNKNOWN, "injected-unknown", stored=True)
HTTP_409: Final = WriteStep(PlaceOutcome.UNKNOWN, "request-in-progress", stored=True)

HTTP_422: Final = WriteStep(PlaceOutcome.UNKNOWN, "idempotency_conflict", stored=True)
HTTP_429: Final = WriteStep(PlaceOutcome.REJECTED, "rate_limited")
NOT_SENT: Final = WriteStep(PlaceOutcome.NOT_SENT, "injected-not-sent")


class ScriptedBroker:
    def __init__(  # noqa: PLR0913
        self,
        clock: Clock,
        *,
        cash: Decimal,
        holdings: tuple[Position, ...] = (),
        place_steps: tuple[WriteStep, ...] = (),
        cancel_steps: tuple[WriteStep, ...] = (),
        symbols: frozenset[str] = DEFAULT_SYMBOLS,
    ) -> None:
        self._clock = clock
        self._cash = cash
        self._holdings = {p.symbol: p for p in holdings}
        self._place_steps = place_steps
        self._cancel_steps = cancel_steps
        self._symbols = symbols
        self._orders: dict[str, BrokerOrder] = {}
        self._by_client: dict[str, tuple[OrderRequest, PlaceResult]] = {}
        self._ids = 0

    async def place(self, request: OrderRequest) -> PlaceResult:
        step, self._place_steps = _take(self._place_steps)
        if step is not None and step.delay_seconds > 0:
            await asyncio.sleep(step.delay_seconds)
        if step is not None and not step.stored:
            return PlaceResult(step.outcome, code=step.code)
        known = self._by_client.get(request.client_order_id)
        if known is not None:
            if step is not None:
                return PlaceResult(step.outcome, code=step.code)
            if _body(known[0]) != _body(request):
                return PlaceResult(PlaceOutcome.UNKNOWN, code="idempotency_conflict")
            return known[1]
        result = self._accept(request)
        self._by_client = {**self._by_client, request.client_order_id: (request, result)}
        if step is not None:
            return PlaceResult(step.outcome, code=step.code)
        return result

    async def cancel(self, broker_order_id: str) -> PlaceResult:
        step, self._cancel_steps = _take(self._cancel_steps)
        if step is not None and step.delay_seconds > 0:
            await asyncio.sleep(step.delay_seconds)
        if step is not None and not step.stored:
            return PlaceResult(step.outcome, code=step.code)
        order = self._orders.get(broker_order_id)
        if order is None:
            return PlaceResult(PlaceOutcome.REJECTED, code="order-not-found")
        if not order.is_open:
            return PlaceResult(PlaceOutcome.REJECTED, code="not-cancelable")
        self._store(replace(order, status=BrokerOrderStatus.CANCELED, close_reason="canceled"))
        if step is not None:
            return PlaceResult(step.outcome, code=step.code)

        return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id=self._next_id())

    async def get_order(self, broker_order_id: str) -> BrokerOrder:
        order = self._orders.get(broker_order_id)
        if order is None:
            raise BrokerOrderNotFoundError(f"scripted order {broker_order_id!r} not found")
        return order

    async def list_orders(self, query: OrderQuery) -> tuple[BrokerOrder, ...]:
        return tuple(
            o
            for o in self._orders.values()
            if o.is_open == query.open
            and (query.symbol is None or o.symbol == query.symbol)
            and query.covers(o.ordered_at)
        )

    async def positions(self) -> tuple[Position, ...]:
        return tuple(p for p in self._holdings.values() if p.quantity > 0)

    async def buying_power(self) -> Decimal:
        return self._cash - self._reserved_cash()

    async def sellable(self, symbol: str) -> Decimal:
        held = self._holdings.get(symbol)
        reserved = sum(
            (_remaining(o) for o in self._open() if o.side is Side.SELL and o.symbol == symbol),
            _ZERO,
        )
        return max((held.quantity if held else _ZERO) - reserved, _ZERO)

    def fill(self, broker_order_id: str, quantity: Decimal, price: Decimal) -> None:

        order = self._orders[broker_order_id]
        done = order.execution.filled_quantity + quantity
        if not order.is_open or quantity <= 0 or done > order.quantity:
            raise InvalidValueError(f"cannot fill {quantity} of {broker_order_id}")
        now = self._clock.now()
        amount = order.execution.filled_amount + quantity * price
        status = (
            BrokerOrderStatus.FILLED
            if done == order.quantity
            else (BrokerOrderStatus.PARTIAL_FILLED)
        )
        execution = BrokerExecution(
            filled_quantity=done,
            filled_amount=amount,
            average_price=amount / done,
            settlement_date=(now + timedelta(days=1)).date() if order.side is Side.SELL else None,
            last_filled_at=now,
            fill_key=f"{broker_order_id}:{done.normalize():f}",
        )
        self._store(replace(order, status=status, execution=execution))
        self._book(order, quantity, price)

    def trade_at(self, price: Decimal) -> None:

        for order in self._open():
            limit = order.limit_price
            if limit is not None and (limit >= price if order.side is Side.BUY else limit <= price):
                self.fill(order.broker_order_id, _remaining(order), price)

    def set_status(
        self, broker_order_id: str, status: str, close_reason: str | None = None
    ) -> None:

        order = self._orders[broker_order_id]
        self._store(replace(order, status=status, close_reason=close_reason))

    def _open(self) -> tuple[BrokerOrder, ...]:
        return tuple(o for o in self._orders.values() if o.is_open)

    def _reserved_cash(self) -> Decimal:
        return sum(
            (_remaining(o) * (o.limit_price or _ZERO) for o in self._open() if o.side is Side.BUY),
            _ZERO,
        )

    def _next_id(self) -> str:
        self._ids += 1
        return f"scripted-{self._ids:08d}"

    def _store(self, order: BrokerOrder) -> None:
        self._orders = {**self._orders, order.broker_order_id: order}

    def _accept(self, request: OrderRequest) -> PlaceResult:
        reason = self._refusal(request)
        if reason is not None:
            return PlaceResult(PlaceOutcome.REJECTED, code=reason)
        order_id = self._next_id()
        self._store(
            BrokerOrder(
                broker_order_id=order_id,
                symbol=request.symbol,
                side=request.side,
                quantity=Decimal(request.quantity),
                limit_price=request.limit_price,
                status=BrokerOrderStatus.PENDING,
                ordered_at=self._clock.now(),
                execution=BrokerExecution(),
            )
        )
        return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id=order_id)

    def _refusal(self, request: OrderRequest) -> str | None:
        if request.symbol not in self._symbols:
            return "symbol-not-tradable"
        if request.limit_price is None:
            return "limit-price-required"
        held = self._holdings.get(request.symbol)
        if request.side is Side.SELL:
            reserved = sum(
                (
                    _remaining(o)
                    for o in self._open()
                    if o.side is Side.SELL and o.symbol == request.symbol
                ),
                _ZERO,
            )
            if request.quantity > (held.quantity if held else _ZERO) - reserved:
                return "insufficient-sellable"
        elif request.quantity * request.limit_price > self._cash - self._reserved_cash():
            return "insufficient-buying-power"
        return None

    def _book(self, order: BrokerOrder, quantity: Decimal, price: Decimal) -> None:
        held = self._holdings.get(order.symbol)
        have = held.quantity if held else _ZERO
        cost = (held.quantity * held.average_price) if held else _ZERO
        if order.side is Side.BUY:
            self._cash -= quantity * price
            total = have + quantity
            position = Position(order.symbol, total, (cost + quantity * price) / total)
        else:
            average = held.average_price if held else price
            position = Position(order.symbol, have - quantity, average)
        self._holdings = {**self._holdings, order.symbol: position}


def _body(request: OrderRequest) -> tuple[str, Side, int, Decimal | None]:

    return (request.symbol, request.side, request.quantity, request.limit_price)


def _remaining(order: BrokerOrder) -> Decimal:
    return order.quantity - order.execution.filled_quantity


def _take(steps: tuple[WriteStep, ...]) -> tuple[WriteStep | None, tuple[WriteStep, ...]]:
    return (steps[0], steps[1:]) if steps else (None, ())
