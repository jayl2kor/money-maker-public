import bisect
import uuid
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from money_maker.core.clock import ensure_utc
from money_maker.execution.ledger import (
    USD,
    Balance,
    BookLedger,
    ConcurrentSendError,
    DuplicateEventError,
    DuplicateOrderError,
    EventCause,
    FillRecord,
    LedgerEntry,
    LedgerLot,
    LedgerRuleError,
    NewOrder,
    OrderEvent,
    OrderKind,
    OrderNotFoundError,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_decisions import DecisionRecord, StateRecord, stored_rows
from money_maker.execution.ledger_rules import (
    cancel_row_code,
    check_cancel_book,
    check_fill_order,
    check_transition,
    closing_cancel_rows,
    fill_lines,
    kept_body_sha256,
    late_cancel_row_end,
    settlement_lines,
    state_after_fill,
    transfer_lines,
    validate_fill,
    validate_new_order,
)
from money_maker.matching.books import Book
from money_maker.replay.in_memory_books import (
    DecisionRetention,
    Event,
    LedgerStore,
    StateRetention,
)

_ZERO = Decimal(0)
OPEN_STATES = frozenset(
    {
        OrderState.INTENDED,
        OrderState.SENDING,
        OrderState.ACCEPTED,
        OrderState.PARTIALLY_FILLED,
        OrderState.UNKNOWN,
    }
)
type _Indexed = tuple[datetime, int, FillRecord]


class InMemoryLedger:
    def __init__(
        self,
        *,
        state_retention: StateRetention = "all",
        decision_retention: DecisionRetention = "all",
    ) -> None:
        self._orders: dict[uuid.UUID, OrderRecord] = {}
        self._client_ids: set[str] = set()
        self._events: dict[uuid.UUID, tuple[OrderEvent, ...]] = {}
        self._fills: dict[uuid.UUID, tuple[FillRecord, ...]] = {}
        self._fill_by_id: dict[uuid.UUID, FillRecord] = {}
        self._by_time: dict[uuid.UUID, list[_Indexed]] = {}
        self._open: dict[uuid.UUID, dict[uuid.UUID, None]] = {}
        self._money = LedgerStore(
            state_retention=state_retention, decision_retention=decision_retention
        )

    async def record_intent(self, order: NewOrder) -> None:
        validate_new_order(order)
        if order.order_id in self._orders or order.client_order_id in self._client_ids:
            msg = f"order {order.order_id} / {order.client_order_id} already recorded"
            raise DuplicateOrderError(msg)
        if order.kind is OrderKind.CANCEL and order.target_order_id is not None:
            check_cancel_book(order, self._order(order.target_order_id))
        record = _record(order)
        event = OrderEvent(
            order.order_id,
            1,
            None,
            OrderState.INTENDED,
            EventCause.INTENT,
            None,
            record.intended_at,
        )
        self._orders[order.order_id] = record
        self._client_ids.add(order.client_order_id)
        self._events[order.order_id] = (event,)
        self._open.setdefault(order.session_id, {})[order.order_id] = None
        if order.decision_id is not None:
            self._money.keep_decision(order.session_id, order.decision_id)

    async def transition(  # noqa: PLR0913
        self,
        order_id: uuid.UUID,
        new_state: OrderState,
        *,
        cause: EventCause,
        at: datetime,
        broker_order_id: str | None = None,
        broker_code: str | None = None,
        sent_body_sha256: str | None = None,
    ) -> None:
        record = self._order(order_id)
        check_transition(record, new_state)
        kept = kept_body_sha256(record, new_state, sent_body_sha256)
        if new_state is OrderState.SENDING and record.state is not OrderState.SENDING:
            self._check_single_sending(record.session_id, order_id)
        self._store_transition(
            record, new_state, cause, ensure_utc(at), broker_order_id, broker_code, kept
        )

    async def record_fill(self, fill: FillRecord, *, cause: EventCause) -> bool:
        validate_fill(fill)
        record = self._order(fill.order_id)
        check_fill_order(record, fill)
        known = self._fills.get(fill.order_id, ())
        if any(f.broker_fill_key == fill.broker_fill_key for f in known):
            return False
        if fill.fill_id in self._fill_by_id:
            msg = f"fill {fill.fill_id} is already recorded"
            raise DuplicateEventError(msg)
        filled_before = sum((f.quantity for f in known), _ZERO)
        new_state = state_after_fill(record, filled_before, fill.quantity)
        check_transition(record, new_state)
        sid = record.session_id
        lines = fill_lines(record, fill, self._money.position(sid, record.book, record.symbol))
        event = Event(lines, fill.fill_id, fill.filled_at, fill_id=fill.fill_id)
        entries = self._money.plan(sid, (event,), {fill.fill_id: record.book})
        stored = replace(fill, filled_at=ensure_utc(fill.filled_at))
        self._fills[fill.order_id] = (*known, stored)
        self._fill_by_id[fill.fill_id] = stored
        indexed = self._by_time.setdefault(sid, [])
        bisect.insort(indexed, (stored.filled_at, len(self._fill_by_id), stored), key=_time_order)
        self._store_transition(record, new_state, cause, stored.filled_at, None, None)
        self._money.store(sid, entries)
        return True

    async def record_settlement(
        self,
        session_id: uuid.UUID,
        *,
        book: Book,
        lots: tuple[uuid.UUID, ...],
        event_id: uuid.UUID,
        at: datetime,
    ) -> None:
        open_lots = {lot.lot_fill_id: lot for lot in self._money.lots(session_id, book)}
        missing = [lot for lot in lots if lot not in open_lots]
        if missing:
            msg = f"lots {missing} are not open in the {book} book"
            raise LedgerRuleError(msg)
        lines = settlement_lines(book, tuple(open_lots[lot] for lot in lots))
        entries = self._money.plan(session_id, (Event(lines, event_id, at),), {})
        self._money.store(session_id, entries)

    async def record_transfer_in(  # noqa: PLR0913
        self,
        session_id: uuid.UUID,
        asset: str,
        quantity: Decimal,
        *,
        cost: Decimal | None,
        event_id: uuid.UUID,
        at: datetime,
        memo: str | None = None,
        book: Book = Book.CORE,
    ) -> None:
        held = self._money.balance(session_id, book, asset).cost_basis
        lines = transfer_lines(book, asset, quantity, cost, held)
        event = Event(lines, event_id, at, memo=memo)
        self._money.store(session_id, self._money.plan(session_id, (event,), {}))

    async def record_decision(self, decision: DecisionRecord, state: StateRecord) -> None:
        decision, state = stored_rows(decision, state)
        entries = self._money.plan_decision(decision)
        self._money.store_decision(decision, state, entries)

    async def recover(self, session_id: uuid.UUID, *, at: datetime) -> tuple[uuid.UUID, ...]:
        targets = {
            OrderState.INTENDED: OrderState.DISCARDED,
            OrderState.SENDING: OrderState.UNKNOWN,
        }
        changed: list[uuid.UUID] = []
        for record in await self.orders(session_id):
            new_state = targets.get(record.state)
            if new_state is not None:
                self._store_transition(
                    record, new_state, EventCause.RECOVERY, ensure_utc(at), None, None
                )
                changed.append(record.order_id)
        return tuple(changed)

    async def get_order(self, order_id: uuid.UUID) -> OrderRecord:
        return self._order(order_id)

    async def orders(self, session_id: uuid.UUID) -> tuple[OrderRecord, ...]:
        found = (o for o in self._orders.values() if o.session_id == session_id)
        return tuple(sorted(found, key=lambda o: (o.intended_at, o.order_id)))

    async def order_events(self, order_id: uuid.UUID) -> tuple[OrderEvent, ...]:
        return self._events.get(order_id, ())

    async def fills(self, order_id: uuid.UUID) -> tuple[FillRecord, ...]:
        return tuple(sorted(self._fills.get(order_id, ()), key=lambda f: (f.filled_at, f.fill_id)))

    async def entries(self, session_id: uuid.UUID) -> tuple[LedgerEntry, ...]:
        return self._money.entries(session_id)

    async def balances(
        self, session_id: uuid.UUID, book: Book | None = None
    ) -> tuple[Balance, ...]:
        return self._money.balances(session_id, book)

    async def open_orders(self, session_id: uuid.UUID) -> tuple[OrderRecord, ...]:
        found = (self._orders[oid] for oid in self._open.get(session_id, {}))
        return tuple(sorted(found, key=lambda o: (o.intended_at, o.order_id)))

    async def last_seq(self, session_id: uuid.UUID) -> int:
        return self._money.last_seq(session_id)

    async def book_ledgers(self, session_id: uuid.UUID) -> tuple[BookLedger, ...]:
        return tuple([await self.book_ledger(session_id, book) for book in Book])

    async def book_ledger(self, session_id: uuid.UUID, book: Book) -> BookLedger:
        lots = tuple(
            LedgerLot(lot.lot_fill_id, self._settle_date(lot.lot_fill_id), lot.amount)
            for lot in self._money.lots(session_id, book)
        )
        balances = self._money.balances(session_id, book)
        return BookLedger(
            book=book,
            cash=next((b.quantity for b in balances if b.asset == USD), _ZERO),
            lots=lots,
            holdings=tuple(b for b in balances if b.asset not in (USD, "USD_UNSETTLED")),
            reinvest_unsettled=self._money.flag(session_id, book),
        )

    async def fills_after(
        self, session_id: uuid.UUID, after: datetime | None
    ) -> tuple[FillRecord, ...]:
        indexed = self._by_time.get(session_id, [])
        start = (
            0
            if after is None
            else bisect.bisect_right(indexed, ensure_utc(after), key=lambda item: item[0])
        )
        return tuple(item[2] for item in sorted(indexed[start:], key=lambda item: item[1]))

    async def decisions(self, session_id: uuid.UUID) -> tuple[DecisionRecord, ...]:
        return self._money.decisions(session_id)

    async def decisions_for(
        self, session_id: uuid.UUID, ids: Iterable[uuid.UUID]
    ) -> tuple[DecisionRecord, ...]:
        return self._money.decisions_for(session_id, ids)

    async def last_decision(self, session_id: uuid.UUID) -> DecisionRecord | None:
        return self._money.last_decision(session_id)

    async def latest_state(self, session_id: uuid.UUID) -> StateRecord | None:
        return self._money.latest_state(session_id)

    def _order(self, order_id: uuid.UUID) -> OrderRecord:
        record = self._orders.get(order_id)
        if record is None:
            msg = f"order {order_id} not found"
            raise OrderNotFoundError(msg)
        return record

    def _settle_date(self, lot_fill_id: uuid.UUID) -> date:
        settle = self._fill_by_id[lot_fill_id].settle_date
        if settle is None:
            msg = f"lot {lot_fill_id} has no settlement date"
            raise LedgerRuleError(msg)
        return settle

    def _check_single_sending(self, session_id: uuid.UUID, order_id: uuid.UUID) -> None:

        open_ = self._open.get(session_id, {})
        if any(self._orders[oid].state is OrderState.SENDING for oid in open_):
            msg = f"session already has an order in 'sending' (order {order_id})"
            raise ConcurrentSendError(msg)

    def _store_transition(  # noqa: PLR0913, PLR0917
        self,
        record: OrderRecord,
        new_state: OrderState,
        cause: EventCause,
        at: datetime,
        broker_order_id: str | None,
        broker_code: str | None,
        sent_body_sha256: str | None = None,
    ) -> None:
        updated = replace(
            record,
            state=new_state,
            sent_body_sha256=sent_body_sha256 or record.sent_body_sha256,
            broker_order_id=broker_order_id or record.broker_order_id,
            sending_at=at if new_state is OrderState.SENDING else record.sending_at,
        )
        events = self._events[record.order_id]
        event = OrderEvent(
            record.order_id, len(events) + 1, record.state, new_state, cause, broker_code, at
        )
        open_ = self._open.get(record.session_id, {})
        closing = closing_cancel_rows(record, new_state, (self._orders[oid] for oid in open_))
        self._orders[record.order_id] = updated
        self._events[record.order_id] = (*events, event)
        if new_state not in OPEN_STATES:
            open_.pop(record.order_id, None)
        code = cancel_row_code(new_state)
        for row, end in closing:
            self._store_transition(row, end, cause, at, None, code)
        target = self._orders.get(record.target_order_id) if record.target_order_id else None
        late = late_cancel_row_end(record, new_state, None if target is None else target.state)
        if late is not None:
            self._store_transition(updated, late[0], cause, at, None, late[1])


def _time_order(item: _Indexed) -> tuple[datetime, int]:
    return item[0], item[1]


def _record(order: NewOrder) -> OrderRecord:
    return OrderRecord(
        order_id=order.order_id,
        session_id=order.session_id,
        client_order_id=order.client_order_id,
        kind=order.kind,
        target_order_id=order.target_order_id,
        symbol=order.symbol,
        side=order.side,
        quantity=order.quantity,
        limit_price=order.limit_price,
        session_window=order.session_window,
        state=OrderState.INTENDED,
        broker_order_id=None,
        intended_at=ensure_utc(order.intended_at),
        sending_at=None,
        expires_at=ensure_utc(order.expires_at) if order.expires_at else None,
        decision_id=order.decision_id,
        stop_price=order.stop_price,
        book=order.book,
        tag=order.tag,
        level=order.level,
        levels=order.levels,
        intent_seq=order.intent_seq,
        funding=order.funding,
        min_notional=order.min_notional,
        min_price=order.min_price,
    )
