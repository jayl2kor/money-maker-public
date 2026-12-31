import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Literal

from money_maker.core.clock import ensure_utc
from money_maker.core.numbers import DECIMAL_CONTEXT
from money_maker.execution.ledger import (
    USD,
    USD_UNSETTLED,
    Balance,
    DuplicateEventError,
    LedgerEntry,
    LedgerRuleError,
)
from money_maker.execution.ledger_decisions import (
    DecisionRecord,
    StateRecord,
    transfer_event_id,
)
from money_maker.execution.ledger_rules import (
    BookPosition,
    LedgerLine,
    LotBalance,
    balance_after,
    book_transfer_lines,
)
from money_maker.matching.books import Book

_ZERO = Decimal(0)
type _Key = tuple[uuid.UUID, Book, str, str, uuid.UUID | None]


type StateRetention = Literal["all", "last"]


type DecisionRetention = Literal["all", "ordered"]


@dataclass(frozen=True, slots=True)
class Event:
    lines: tuple[LedgerLine, ...]
    event_id: uuid.UUID
    at: datetime
    fill_id: uuid.UUID | None = None
    memo: str | None = None


@dataclass
class _Session:
    entries: list[LedgerEntry] = field(default_factory=list[LedgerEntry])
    keys: set[_Key] = field(default_factory=set[_Key])
    balances: dict[tuple[Book, str], Balance] = field(
        default_factory=dict[tuple[Book, str], Balance]
    )
    lots: dict[Book, dict[uuid.UUID, Decimal]] = field(
        default_factory=lambda: {book: {} for book in Book}
    )
    decisions: list[DecisionRecord] = field(default_factory=list[DecisionRecord])
    decision_keys: set[uuid.UUID | datetime] = field(default_factory=set[uuid.UUID | datetime])
    ordered: set[uuid.UUID] = field(default_factory=set[uuid.UUID])
    last_decision: DecisionRecord | None = None
    flags: dict[Book, tuple[datetime, bool]] = field(
        default_factory=dict[Book, tuple[datetime, bool]]
    )
    states: list[StateRecord] = field(default_factory=list[StateRecord])


class LedgerStore:
    def __init__(
        self,
        *,
        state_retention: StateRetention = "all",
        decision_retention: DecisionRetention = "all",
    ) -> None:
        self._sessions: dict[uuid.UUID, _Session] = {}
        self._retention = state_retention
        self._decision_retention = decision_retention

    def _session(self, session_id: uuid.UUID) -> _Session:
        found = self._sessions.get(session_id)
        if found is None:
            found = self._sessions[session_id] = _Session()
        return found

    def entries(self, session_id: uuid.UUID) -> tuple[LedgerEntry, ...]:
        return tuple(self._session(session_id).entries)

    def last_seq(self, session_id: uuid.UUID) -> int:
        return len(self._session(session_id).entries)

    def balance(self, session_id: uuid.UUID, book: Book, asset: str) -> Balance:
        found = self._session(session_id).balances.get((book, asset))
        return found or Balance(book, asset, _ZERO, _ZERO, 0)

    def balances(self, session_id: uuid.UUID, book: Book | None) -> tuple[Balance, ...]:
        found = self._session(session_id).balances.values()
        chosen = (b for b in found if book is None or b.book is book)
        return tuple(sorted(chosen, key=lambda b: (b.book.value, b.asset)))

    def position(self, session_id: uuid.UUID, book: Book, symbol: str) -> BookPosition:
        held = self.balance(session_id, book, symbol)
        cash = self.balance(session_id, book, USD).quantity
        return BookPosition(cash, self.lots(session_id, book), held.quantity, held.cost_basis)

    def lots(self, session_id: uuid.UUID, book: Book) -> tuple[LotBalance, ...]:
        open_lots = self._session(session_id).lots[book]
        return tuple(LotBalance(lot, amount) for lot, amount in open_lots.items())

    def decisions(self, session_id: uuid.UUID) -> tuple[DecisionRecord, ...]:
        return tuple(sorted(self._session(session_id).decisions, key=lambda d: d.bar_end))

    def decisions_for(
        self, session_id: uuid.UUID, ids: Iterable[uuid.UUID]
    ) -> tuple[DecisionRecord, ...]:
        wanted = frozenset(ids)
        return tuple(d for d in self.decisions(session_id) if d.decision_id in wanted)

    def last_decision(self, session_id: uuid.UUID) -> DecisionRecord | None:
        return self._session(session_id).last_decision

    def latest_state(self, session_id: uuid.UUID) -> StateRecord | None:
        states = self._session(session_id).states
        return states[-1] if states else None

    def flag(self, session_id: uuid.UUID, book: Book) -> bool:

        found = self._session(session_id).flags.get(book)
        return found[1] if found is not None else False

    def plan(
        self, session_id: uuid.UUID, events: tuple[Event, ...], fill_books: Mapping[uuid.UUID, Book]
    ) -> tuple[LedgerEntry, ...]:
        session = self._session(session_id)
        taken: set[_Key] = set()
        planned: list[LedgerEntry] = []
        for event in events:
            for line in event.lines:
                key = (event.event_id, line.book, line.asset, line.kind, line.lot_fill_id)
                if key in session.keys or key in taken:
                    msg = f"event {event.event_id} is already booked in session {session_id}"
                    raise DuplicateEventError(msg)
                if event.fill_id is not None and fill_books.get(event.fill_id) is not line.book:
                    msg = f"fill {event.fill_id} line book {line.book} differs from its order"
                    raise LedgerRuleError(msg)
                taken.add(key)
                seq = len(session.entries) + len(planned) + 1
                planned.append(self._entry(session_id, seq, line, event))
        return tuple(planned)

    def plan_decision(self, decision: DecisionRecord) -> tuple[LedgerEntry, ...]:
        sid = decision.session_id
        if self._recorded(self._session(sid), decision):
            msg = f"decision for {decision.bar_end.isoformat()} already recorded in session {sid}"
            raise DuplicateEventError(msg)
        cash = {book: self.balance(sid, book, USD).quantity for book in Book}
        events: list[Event] = []
        for seq, transfer in enumerate(decision.directives.transfers, start=1):
            lines = book_transfer_lines(transfer, cash[transfer.source], decision.decision_id)
            cash[transfer.source] -= transfer.amount
            cash[transfer.target] += transfer.amount
            event_id = transfer_event_id(decision.decision_id, seq)
            events.append(Event(lines, event_id, decision.bar_end))
        return self.plan(sid, tuple(events), {})

    def store(self, session_id: uuid.UUID, entries: tuple[LedgerEntry, ...]) -> None:
        session = self._session(session_id)
        for entry in entries:
            self._apply(session, entry)

    def store_decision(
        self, decision: DecisionRecord, state: StateRecord, entries: tuple[LedgerEntry, ...]
    ) -> None:
        session = self._session(decision.session_id)
        stored = replace(decision, bar_end=ensure_utc(decision.bar_end))
        last = session.last_decision
        if self._decision_retention == "ordered":
            if last is not None and last.decision_id not in session.ordered:
                if not session.decisions or session.decisions[-1] is not last:
                    msg = (
                        f"session {decision.session_id}: the last kept decision is not "
                        f"{last.decision_id}; ordered retention would drop another one"
                    )
                    raise LedgerRuleError(msg)
                _ = session.decisions.pop()
        else:
            session.decision_keys.update((stored.decision_id, stored.bar_end))
        session.decisions.append(stored)
        if last is None or stored.bar_end > last.bar_end:
            session.last_decision = stored
        for book in Book:
            flag = stored.directives.flag(book)
            known = session.flags.get(book)
            if flag is not None and (known is None or stored.bar_end > known[0]):
                session.flags[book] = (stored.bar_end, flag)
        if self._retention == "last":
            session.states = [state]
        else:
            session.states.append(state)
        self.store(decision.session_id, entries)

    def keep_decision(self, session_id: uuid.UUID, decision_id: uuid.UUID) -> None:

        if self._decision_retention == "ordered":
            self._session(session_id).ordered.add(decision_id)

    def _recorded(self, session: _Session, decision: DecisionRecord) -> bool:

        if self._decision_retention == "ordered":
            last = session.last_decision
            return last is not None and (
                decision.decision_id == last.decision_id
                or ensure_utc(decision.bar_end) <= last.bar_end
            )
        known = session.decision_keys
        return decision.decision_id in known or ensure_utc(decision.bar_end) in known

    @staticmethod
    def _apply(session: _Session, entry: LedgerEntry) -> None:
        key = (entry.book, entry.asset)
        current = session.balances.get(key) or Balance(entry.book, entry.asset, _ZERO, _ZERO, 0)
        line = LedgerLine(
            entry.book,
            entry.asset,
            entry.quantity_delta,
            entry.cost_delta,
            entry.kind,
            cost_after=entry.cost_basis_after,
        )
        quantity, cost = balance_after(current.quantity, current.cost_basis, line)
        session.balances[key] = Balance(entry.book, entry.asset, quantity, cost, entry.seq)
        if entry.asset == USD_UNSETTLED and entry.lot_fill_id is not None:
            lots = session.lots[entry.book]
            left = DECIMAL_CONTEXT.add(lots.get(entry.lot_fill_id, _ZERO), entry.quantity_delta)
            if left:
                lots[entry.lot_fill_id] = left
            else:
                lots.pop(entry.lot_fill_id, None)
        session.keys.add((entry.event_id, entry.book, entry.asset, entry.kind, entry.lot_fill_id))
        session.entries.append(entry)

    @staticmethod
    def _entry(session_id: uuid.UUID, seq: int, line: LedgerLine, event: Event) -> LedgerEntry:
        return LedgerEntry(
            session_id,
            seq,
            line.asset,
            line.quantity_delta,
            line.cost_delta,
            line.kind,
            event.fill_id,
            event.event_id,
            event.memo,
            ensure_utc(event.at),
            book=line.book,
            lot_fill_id=line.lot_fill_id,
            decision_id=line.decision_id,
            cost_basis_after=line.cost_after,
        )
