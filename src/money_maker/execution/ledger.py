import uuid
from collections.abc import Iterable
from dataclasses import KW_ONLY, dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from money_maker.core.errors import MoneyMakerError
from money_maker.execution.broker import FillBasis
from money_maker.execution.ledger_decisions import DecisionRecord, StateRecord
from money_maker.matching.books import Book
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession, Side

USD = "USD"
USD_UNSETTLED = "USD_UNSETTLED"
TRADABLE_SYMBOLS = frozenset({"SOXL", "SOXS"})
ASSETS = frozenset({USD, USD_UNSETTLED}) | TRADABLE_SYMBOLS


class OrderState(StrEnum):
    INTENDED = "intended"
    SENDING = "sending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    EXPIRED = "expired"
    DISCARDED = "discarded"
    NOT_RECEIVED = "not_received"


class OrderKind(StrEnum):
    CREATE = "create"
    CANCEL = "cancel"


class EventCause(StrEnum):
    INTENT = "intent"
    SEND_RESULT = "send_result"
    POLL = "poll"
    RECONCILE = "reconcile"
    OPERATOR = "operator"
    RECOVERY = "recovery"
    EXPIRY = "expiry"


class EntryKind(StrEnum):
    TRANSFER_IN = "transfer_in"
    FILL_BUY = "fill_buy"
    FILL_SELL = "fill_sell"
    FEE = "fee"
    TAX = "tax"
    SETTLEMENT = "settlement"
    CASH_ALLOCATION = "cash_allocation"
    ADJUSTMENT = "adjustment"
    BOOK_TRANSFER = "book_transfer"


class FillSource(StrEnum):
    BROKER = "broker"
    PAPER = "paper"


class LedgerError(MoneyMakerError):
    pass


class OrderNotFoundError(LedgerError):
    pass


class DuplicateOrderError(LedgerError):
    pass


class IllegalTransitionError(LedgerError):
    pass


class ConcurrentSendError(LedgerError):
    pass


class DuplicateEventError(LedgerError):
    pass


class LedgerRuleError(LedgerError):
    pass


class BrokerOrderIdTakenError(LedgerRuleError):
    pass


@dataclass(frozen=True, slots=True)
class NewOrder:
    order_id: uuid.UUID
    session_id: uuid.UUID
    client_order_id: str
    symbol: str
    side: Side
    quantity: Decimal | None
    limit_price: Decimal | None
    session_window: MarketSession
    intended_at: datetime
    kind: OrderKind = OrderKind.CREATE
    target_order_id: uuid.UUID | None = None
    expires_at: datetime | None = None
    decision_id: uuid.UUID | None = None
    stop_price: Decimal | None = None

    _: KW_ONLY
    book: Book

    tag: str | None = None
    level: int | None = None
    levels: int | None = None
    intent_seq: int | None = None
    funding: tuple[FundingLot, ...] | None = None
    min_notional: Decimal | None = None
    min_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OrderRecord:
    order_id: uuid.UUID
    session_id: uuid.UUID
    client_order_id: str
    kind: OrderKind
    target_order_id: uuid.UUID | None
    symbol: str
    side: Side
    quantity: Decimal | None
    limit_price: Decimal | None
    session_window: MarketSession
    state: OrderState
    broker_order_id: str | None
    intended_at: datetime
    sending_at: datetime | None
    expires_at: datetime | None
    decision_id: uuid.UUID | None
    stop_price: Decimal | None = None
    _: KW_ONLY
    book: Book
    tag: str | None = None
    level: int | None = None
    levels: int | None = None
    intent_seq: int | None = None
    funding: tuple[FundingLot, ...] | None = None
    min_notional: Decimal | None = None
    min_price: Decimal | None = None
    sent_body_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class OrderEvent:
    order_id: uuid.UUID
    seq: int
    prev_state: OrderState | None
    new_state: OrderState
    cause: EventCause
    broker_code: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class FillRecord:
    fill_id: uuid.UUID
    order_id: uuid.UUID
    broker_fill_key: str
    quantity: Decimal
    amount: Decimal
    avg_price: Decimal
    fee: Decimal
    tax: Decimal
    filled_at: datetime
    source: FillSource
    basis: FillBasis | None = None
    settle_date: date | None = None


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    session_id: uuid.UUID
    seq: int
    asset: str
    quantity_delta: Decimal
    cost_delta: Decimal | None
    kind: EntryKind
    fill_id: uuid.UUID | None
    event_id: uuid.UUID
    memo: str | None
    occurred_at: datetime
    _: KW_ONLY
    book: Book
    lot_fill_id: uuid.UUID | None = None
    decision_id: uuid.UUID | None = None
    cost_basis_after: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Balance:
    book: Book
    asset: str
    quantity: Decimal
    cost_basis: Decimal
    last_seq: int


@dataclass(frozen=True, slots=True)
class LedgerLot:
    lot_fill_id: uuid.UUID
    settle_date: date
    amount: Decimal


@dataclass(frozen=True, slots=True)
class BookLedger:
    book: Book
    cash: Decimal
    lots: tuple[LedgerLot, ...]
    holdings: tuple[Balance, ...]
    reinvest_unsettled: bool


@runtime_checkable
class Ledger(Protocol):
    async def record_intent(self, order: NewOrder) -> None: ...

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
    ) -> None: ...

    async def record_fill(self, fill: FillRecord, *, cause: EventCause) -> bool: ...

    async def record_settlement(
        self,
        session_id: uuid.UUID,
        *,
        book: Book,
        lots: tuple[uuid.UUID, ...],
        event_id: uuid.UUID,
        at: datetime,
    ) -> None: ...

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
    ) -> None: ...

    async def record_decision(self, decision: DecisionRecord, state: StateRecord) -> None: ...

    async def recover(self, session_id: uuid.UUID, *, at: datetime) -> tuple[uuid.UUID, ...]: ...

    async def get_order(self, order_id: uuid.UUID) -> OrderRecord: ...

    async def orders(self, session_id: uuid.UUID) -> tuple[OrderRecord, ...]: ...

    async def open_orders(self, session_id: uuid.UUID) -> tuple[OrderRecord, ...]: ...

    async def order_events(self, order_id: uuid.UUID) -> tuple[OrderEvent, ...]: ...

    async def fills(self, order_id: uuid.UUID) -> tuple[FillRecord, ...]: ...

    async def entries(self, session_id: uuid.UUID) -> tuple[LedgerEntry, ...]: ...

    async def balances(
        self, session_id: uuid.UUID, book: Book | None = None
    ) -> tuple[Balance, ...]: ...

    async def book_ledger(self, session_id: uuid.UUID, book: Book) -> BookLedger: ...

    async def book_ledgers(self, session_id: uuid.UUID) -> tuple[BookLedger, ...]: ...

    async def last_seq(self, session_id: uuid.UUID) -> int: ...

    async def fills_after(
        self, session_id: uuid.UUID, after: datetime | None
    ) -> tuple[FillRecord, ...]: ...

    async def decisions(self, session_id: uuid.UUID) -> tuple[DecisionRecord, ...]: ...

    async def last_decision(self, session_id: uuid.UUID) -> DecisionRecord | None: ...

    async def latest_state(self, session_id: uuid.UUID) -> StateRecord | None: ...


@runtime_checkable
class DecisionLookup(Protocol):
    async def decisions_for(
        self, session_id: uuid.UUID, ids: Iterable[uuid.UUID]
    ) -> tuple[DecisionRecord, ...]: ...
