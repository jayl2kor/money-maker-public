import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from money_maker.core.clock import Clock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import (
    Broker,
    BrokerOrder,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
)
from money_maker.execution.ledger import (
    BrokerOrderIdTakenError,
    EventCause,
    IllegalTransitionError,
    Ledger,
    LedgerRuleError,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_decisions import JsonValue
from money_maker.execution.reconcile_cases import CaseResolution, CaseStore
from money_maker.execution.reconcile_match import (
    MatchWindow,
    candidates,
    list_days,
    matchable,
    same_terms,
    sending_start,
)
from money_maker.execution.shadow_broker import SHADOW_CODE, ShadowBroker
from money_maker.matching.market import Side

_LOG = logging.getLogger(__name__)

CONFLICT_CODE = "idempotency_conflict"
GATEWAY_HALTED_CODE = "halted"
RESOLVED_BY = "reconcile"


_TRANSIENT = frozenset({"rate_limited", "connect_failed", "deadline_exceeded"})


_UNREAD = frozenset({"unconfirmed_account", "ledger_unavailable"})
_UNSETTLED = (OrderState.INTENDED, OrderState.SENDING, OrderState.UNKNOWN)


class StepKind(StrEnum):
    DONE = "done"
    RETRY = "retry"
    CASE = "case"
    HALT = "halt"
    DEFERRED = "deferred"


@dataclass(frozen=True, slots=True)
class Step:
    kind: StepKind
    state: OrderState | None = None
    delay: timedelta = timedelta(0)
    reason: str = ""
    candidates: tuple[str, ...] = ()


class AlertKind(StrEnum):
    CASE_OPENED = "case_opened"
    HALT = "halt"
    GATEWAY_HALTED = "gateway_halted"
    OPERATOR_CONFLICT = "operator_conflict"


@dataclass(frozen=True, slots=True)
class ReconcileAlert:
    kind: AlertKind
    order_id: uuid.UUID
    session_id: uuid.UUID
    symbol: str
    reason: str
    candidates: tuple[str, ...] = ()


type Alert = Callable[[ReconcileAlert], Awaitable[None]]
type Sleep = Callable[[float], Awaitable[None]]
type MayResend = Callable[[OrderRecord], bool]
type _Looked = tuple[tuple[BrokerOrder, ...], frozenset[str]]


@dataclass(frozen=True, slots=True)
class ReconcileConfig:
    resend_window: timedelta = timedelta(minutes=8)
    resend_interval: timedelta = timedelta(seconds=1)
    wait_interval: timedelta = timedelta(seconds=30)
    confirm_after: timedelta = timedelta(minutes=15)
    give_up_after: timedelta = timedelta(minutes=30)
    realert_after: timedelta = timedelta(minutes=30)
    window: MatchWindow = field(default_factory=MatchWindow)

    def __post_init__(self) -> None:
        zero = timedelta(0)
        positive = (
            self.resend_interval,
            self.wait_interval,
            self.resend_window,
            self.realert_after,
        )
        if min(positive) <= zero:
            raise InvalidValueError("reconcile intervals and the resend window must be positive")
        if not self.resend_window < self.confirm_after < self.give_up_after:
            raise InvalidValueError("resend window < confirm after < give up after is required")


@dataclass(slots=True)
class _Pass:
    order: OrderRecord
    now: datetime
    trail: list[JsonValue] = field(default_factory=list[JsonValue])

    @property
    def elapsed(self) -> timedelta:
        return self.now - sending_start(self.order)

    def note(self, step: str, **detail: JsonValue) -> None:
        self.trail.append({"at": self.now.isoformat(), "step": step, **detail})


def _request(order: OrderRecord) -> OrderRequest:

    return OrderRequest(
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=order.side,
        quantity=int(order.quantity or 0),
        limit_price=order.limit_price,
        book=order.book,
        session_window=order.session_window,
        expect_body_sha256=order.sent_body_sha256,
    )


class Reconciler:
    def __init__(  # noqa: PLR0913
        self,
        ledger: Ledger,
        broker: Broker,
        cases: CaseStore,
        clock: Clock,
        alert: Alert,
        *,
        may_resend: MayResend,
        resend_ready: Callable[[], Awaitable[bool]] | None = None,
        config: ReconcileConfig | None = None,
    ) -> None:
        self._ledger = ledger
        self._broker = broker
        self._cases = cases
        self._clock = clock
        self._alert = alert

        self._shadow = isinstance(broker, ShadowBroker)
        self._may_resend = may_resend
        self._resend_ready = resend_ready
        self._config = config or ReconcileConfig()
        self._resend_closed: set[uuid.UUID] = set()
        self._last_resend: dict[uuid.UUID, datetime] = {}
        self._alerted: dict[tuple[uuid.UUID, AlertKind], datetime] = {}
        self._halt_unalerted: set[uuid.UUID] = set()

        self._untold: dict[uuid.UUID, tuple[ReconcileAlert, datetime]] = {}

    async def reconcile_order(self, order_id: uuid.UUID) -> Step:

        record = await self._ledger.get_order(order_id)
        if record.state is not OrderState.UNKNOWN:
            return Step(StepKind.DONE, record.state)
        ctx = _Pass(record, self._clock.now())
        if self._shadow:
            return await self._close(ctx, OrderState.NOT_RECEIVED, SHADOW_CODE)
        if record.kind is OrderKind.CANCEL:
            return await self._open(ctx, StepKind.DEFERRED, "cancel_unknown")
        step = await self._decide(ctx)
        if step.kind is StepKind.RETRY and ctx.elapsed >= self._config.give_up_after:
            return await self._open(ctx, StepKind.CASE, "timed_out")
        return step

    async def run_order(self, order_id: uuid.UUID, sleep: Sleep) -> Step:

        while True:
            step = await self.reconcile_order(order_id)
            if step.kind is not StepKind.RETRY:
                return step
            await sleep(step.delay.total_seconds())

    async def reconcile_session(self, session_id: uuid.UUID) -> tuple[tuple[uuid.UUID, Step], ...]:

        await self._tell_again()
        unknown = [
            o for o in await self._ledger.open_orders(session_id) if o.state is OrderState.UNKNOWN
        ]
        done: list[tuple[uuid.UUID, Step]] = []
        for order in unknown:
            try:
                step = await self.reconcile_order(order.order_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOG.exception(
                    "reconcile of order %s failed; asked again next time", order.order_id
                )
                step = Step(StepKind.RETRY, delay=self._config.wait_interval, reason="error")
            done.append((order.order_id, step))
        return tuple(done)

    async def _decide(self, ctx: _Pass) -> Step:
        if not matchable(ctx.order):
            return await self._open(ctx, StepKind.CASE, "not_matchable")
        if await self._halted(ctx.order):
            return await self._open(ctx, StepKind.HALT, CONFLICT_CODE)
        await self._retry_halted_alert(ctx)
        resend_open = (
            timedelta(0) <= ctx.elapsed <= self._config.resend_window
            and ctx.order.order_id not in self._resend_closed
            and self._may_resend(ctx.order)
        )
        if resend_open and (step := await self._ask_again(ctx)) is not None:
            return step
        return await self._match(ctx)

    async def _ask_again(self, ctx: _Pass) -> Step | None:

        if ctx.order.side is Side.SELL:
            looked = await self._look(ctx)
            if looked is None:
                return Step(StepKind.RETRY, delay=self._config.resend_interval, reason="unlisted")
            if (step := await self._listed(ctx, looked)) is not None:
                return step
        return await self._resend(ctx)

    async def _resend(self, ctx: _Pass) -> Step | None:

        if self._resend_ready is not None and (
            not await self._resend_ready() or not self._may_resend(ctx.order)
        ):
            return None
        self._last_resend[ctx.order.order_id] = ctx.now
        retry = Step(StepKind.RETRY, delay=self._config.resend_interval)
        try:
            result = await self._broker.place(_request(ctx.order))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            ctx.note("resend", error=type(exc).__name__)
            return replace(retry, reason="resend_failed")
        ctx.note("resend", outcome=result.outcome.value, code=result.code)
        if result.outcome is PlaceOutcome.ACCEPTED and result.broker_order_id is not None:
            return await self._link(ctx, result.broker_order_id, result.sent_body_sha256)
        if result.outcome is PlaceOutcome.UNKNOWN and result.code == CONFLICT_CODE:
            return await self._open(ctx, StepKind.HALT, CONFLICT_CODE)

        unread = result.code in _UNREAD and ctx.order.side is Side.SELL
        if result.outcome is PlaceOutcome.UNKNOWN or result.code in _TRANSIENT or unread:
            return replace(retry, reason=result.code or result.outcome.value)
        self._resend_closed.add(ctx.order.order_id)
        if result.outcome is PlaceOutcome.NOT_SENT and result.code == GATEWAY_HALTED_CODE:
            self._halt_unalerted.add(ctx.order.order_id)
            await self._retry_halted_alert(ctx)
        return None

    async def _retry_halted_alert(self, ctx: _Pass) -> None:

        if ctx.order.order_id not in self._halt_unalerted:
            return
        if await self._alert_once(ctx, AlertKind.GATEWAY_HALTED, GATEWAY_HALTED_CODE, ()):
            self._halt_unalerted.discard(ctx.order.order_id)

    async def _match(self, ctx: _Pass) -> Step:

        looked = await self._look(ctx)
        if looked is None:
            return Step(StepKind.RETRY, delay=self._config.wait_interval, reason="list_failed")
        if (step := await self._listed(ctx, looked)) is not None:
            return step
        if ctx.elapsed < self._config.confirm_after:
            return Step(StepKind.RETRY, delay=self._config.wait_interval, reason="no_candidate")
        return await self._confirm_not_received(ctx)

    async def _listed(self, ctx: _Pass, looked: _Looked) -> Step | None:

        found = self._found(ctx, *looked)
        ids = tuple(c.broker_order_id for c in found)
        if len(found) > 1:
            return await self._open(ctx, StepKind.CASE, "several_candidates", ids)
        return await self._link_alone(ctx, found[0].broker_order_id, ids) if found else None

    async def _confirm_not_received(self, ctx: _Pass) -> Step:

        looked = await self._look(ctx)
        if looked is None:
            return Step(StepKind.RETRY, delay=self._config.wait_interval, reason="list_failed")
        if (step := await self._listed(ctx, looked)) is not None:
            return step
        listed, held = looked
        mine = ctx.order.side
        if any(o.is_open and o.side is mine and o.broker_order_id not in held for o in listed):
            return await self._open(ctx, StepKind.CASE, "open_order_same_side")
        blocked = await self._position_check(ctx)
        if blocked is not None:
            return blocked
        return await self._close(ctx, OrderState.NOT_RECEIVED, "reconcile_no_candidate")

    async def _position_check(self, ctx: _Pass) -> Step | None:

        try:
            held = await self._broker_quantity(ctx.order.symbol)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            ctx.note("positions", error=type(exc).__name__)
            return Step(StepKind.RETRY, delay=self._config.wait_interval, reason="position_failed")
        ledger_held = await self._ledger_quantity(ctx.order)
        ctx.note("positions", broker=str(held), ledger=str(ledger_held))
        if held != ledger_held:
            return await self._open(ctx, StepKind.CASE, "position_mismatch")
        return None

    async def _link_alone(self, ctx: _Pass, broker_order_id: str, ids: tuple[str, ...]) -> Step:

        peers = await self._peers(ctx.order)
        if any(p.state is OrderState.UNKNOWN for p in peers):
            return await self._open(ctx, StepKind.CASE, "indistinguishable_unknown_orders", ids)
        if peers:
            return Step(StepKind.RETRY, delay=self._config.wait_interval, reason="peer_unsettled")
        return await self._link(ctx, broker_order_id, None)

    def _found(
        self, ctx: _Pass, listed: tuple[BrokerOrder, ...], held: frozenset[str]
    ) -> tuple[BrokerOrder, ...]:

        last = self._last_resend.get(ctx.order.order_id)
        if last is None:
            last = sending_start(ctx.order) + self._config.resend_window
        return candidates(ctx.order, listed, held, self._config.window, last)

    async def _look(self, ctx: _Pass) -> _Looked | None:

        order = ctx.order
        first, last = list_days(order)
        try:
            open_orders = await self._broker.list_orders(OrderQuery(True, order.symbol))
            closed = await self._broker.list_orders(OrderQuery(False, order.symbol, first, last))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            ctx.note("list", error=type(exc).__name__)
            return None
        ctx.note("list", open=len(open_orders), closed=len(closed))
        held = frozenset(
            o.broker_order_id
            for o in await self._ledger.orders(order.session_id)
            if o.broker_order_id is not None
        )
        return (*open_orders, *closed), held

    async def _peers(self, order: OrderRecord) -> list[OrderRecord]:

        return [
            o
            for o in await self._ledger.orders(order.session_id)
            if o.order_id != order.order_id
            and o.state in _UNSETTLED
            and o.broker_order_id is None
            and same_terms(o, order)
        ]

    async def _broker_quantity(self, symbol: str) -> Decimal:
        held = [p.quantity for p in await self._broker.positions() if p.symbol == symbol]
        return sum(held, Decimal(0))

    async def _ledger_quantity(self, order: OrderRecord) -> Decimal:
        balances = await self._ledger.balances(order.session_id)
        return sum((b.quantity for b in balances if b.asset == order.symbol), Decimal(0))

    async def _halted(self, order: OrderRecord) -> bool:
        case = await self._cases.open_case_of(order.order_id)
        return case is not None and any(
            isinstance(a, dict) and a.get("step") == StepKind.HALT.value for a in case.attempts
        )

    async def _link(self, ctx: _Pass, broker_order_id: str, digest: str | None) -> Step:

        ctx.note("link", broker_order_id=broker_order_id)
        try:
            await self._ledger.transition(
                ctx.order.order_id,
                OrderState.ACCEPTED,
                cause=EventCause.RECONCILE,
                at=ctx.now,
                broker_order_id=broker_order_id,
                broker_code="reconcile",
                sent_body_sha256=digest,
            )
        except IllegalTransitionError:
            await self._operator_conflict(ctx, broker_order_id)
            return await self._settled_elsewhere(ctx)
        except BrokerOrderIdTakenError:
            return await self._open(ctx, StepKind.CASE, "broker_order_id_taken", (broker_order_id,))
        except (LedgerRuleError, InvalidValueError):
            return await self._open(ctx, StepKind.HALT, "body_digest_changed")
        await self._finish(ctx, CaseResolution.FILL_CONFIRMED)
        return Step(StepKind.DONE, OrderState.ACCEPTED)

    async def _close(self, ctx: _Pass, state: OrderState, code: str) -> Step:
        ctx.note("close", state=state.value)
        try:
            await self._ledger.transition(
                ctx.order.order_id,
                state,
                cause=EventCause.RECONCILE,
                at=ctx.now,
                broker_code=code,
            )
        except IllegalTransitionError:
            return await self._settled_elsewhere(ctx)
        await self._finish(ctx, CaseResolution.NOT_RECEIVED)
        return Step(StepKind.DONE, state)

    async def _operator_conflict(self, ctx: _Pass, broker_order_id: str) -> None:

        order_id = ctx.order.order_id
        if (await self._ledger.get_order(order_id)).state is not OrderState.NOT_RECEIVED:
            return
        events = await self._ledger.order_events(order_id)
        if not events or events[-1].cause is not EventCause.OPERATOR:
            return
        await self._tell_conflict(
            ReconcileAlert(
                AlertKind.OPERATOR_CONFLICT,
                order_id,
                ctx.order.session_id,
                ctx.order.symbol,
                "the broker holds the order the operator closed not_received",
                (broker_order_id,),
            ),
            ctx.now,
        )

    async def _tell_conflict(self, alert: ReconcileAlert, now: datetime) -> None:
        self._untold[alert.order_id] = (alert, now)
        if await self._tell(alert):
            del self._untold[alert.order_id]

    async def _tell_again(self) -> None:

        now = self._clock.now()
        for alert, tried in tuple(self._untold.values()):
            if now - tried >= self._config.wait_interval:
                await self._tell_conflict(alert, now)

    async def _settled_elsewhere(self, ctx: _Pass) -> Step:
        now = await self._ledger.get_order(ctx.order.order_id)
        self._forget(ctx.order.order_id)
        return Step(StepKind.DONE, now.state)

    async def _finish(self, ctx: _Pass, resolution: CaseResolution) -> None:

        case = await self._cases.open_case_of(ctx.order.order_id)
        if case is not None:
            resolved: JsonValue = {"at": ctx.now.isoformat(), "step": "resolved"}
            await self._cases.add_attempt(case.case_id, resolved)
            await self._cases.resolve(case.case_id, resolution, by=RESOLVED_BY, at=ctx.now)
        self._forget(ctx.order.order_id)

    def _forget(self, order_id: uuid.UUID) -> None:
        self._resend_closed.discard(order_id)
        self._last_resend.pop(order_id, None)
        self._halt_unalerted.discard(order_id)
        for kind in AlertKind:
            self._alerted.pop((order_id, kind), None)

    async def _open(
        self, ctx: _Pass, kind: StepKind, reason: str, found: tuple[str, ...] = ()
    ) -> Step:

        ctx.note(kind.value, reason=reason)
        existing = await self._cases.open_case_of(ctx.order.order_id)
        if existing is None or not _is_last(existing.attempts, kind, reason):
            attempt: JsonValue = {
                "at": ctx.now.isoformat(),
                "step": kind.value,
                "reason": reason,
                "trail": ctx.trail,
            }
            await self._cases.open_case(
                ctx.order.order_id, at=ctx.now, attempt=attempt, candidates=found
            )
        await self._notify(ctx, kind, reason, found)
        return Step(kind, reason=reason, candidates=found)

    async def _notify(
        self, ctx: _Pass, kind: StepKind, reason: str, found: tuple[str, ...]
    ) -> None:

        alert_kind = AlertKind.HALT if kind is StepKind.HALT else AlertKind.CASE_OPENED
        _ = await self._alert_once(ctx, alert_kind, reason, found)

    async def _alert_once(
        self, ctx: _Pass, alert_kind: AlertKind, reason: str, found: tuple[str, ...]
    ) -> bool:

        key = (ctx.order.order_id, alert_kind)
        last = self._alerted.get(key)
        if last is not None and ctx.now - last < self._config.realert_after:
            return True
        order = ctx.order
        alert = ReconcileAlert(
            alert_kind, order.order_id, order.session_id, order.symbol, reason, found
        )
        if not await self._tell(alert):
            return False
        self._alerted[key] = ctx.now
        return True

    async def _tell(self, alert: ReconcileAlert) -> bool:

        try:
            await self._alert(alert)
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.exception("alert for order %s failed; tried again next time", alert.order_id)
            return False
        return True


def _is_last(attempts: tuple[JsonValue, ...], kind: StepKind, reason: str) -> bool:

    if not attempts:
        return False
    last = attempts[-1]
    return (
        isinstance(last, dict) and last.get("step") == kind.value and last.get("reason") == reason
    )
