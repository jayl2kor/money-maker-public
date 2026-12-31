from dataclasses import KW_ONLY, dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from money_maker.core.errors import InvalidValueError, MoneyMakerError
from money_maker.core.numbers import parse_price
from money_maker.matching.books import Book
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession, Side

_KST: Final = ZoneInfo("Asia/Seoul")


class PlaceOutcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"


class BrokerOrderStatus(StrEnum):
    PENDING = "PENDING"
    PARTIAL_FILLED = "PARTIAL_FILLED"
    FILLED = "FILLED"
    PENDING_CANCEL = "PENDING_CANCEL"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    CANCEL_REJECTED = "CANCEL_REJECTED"
    PENDING_REPLACE = "PENDING_REPLACE"
    REPLACED = "REPLACED"
    REPLACE_REJECTED = "REPLACE_REJECTED"


OPEN_STATUSES = frozenset(
    {BrokerOrderStatus.PENDING, BrokerOrderStatus.PARTIAL_FILLED, BrokerOrderStatus.PENDING_CANCEL}
)


class BrokerError(MoneyMakerError):
    pass


class BrokerOrderNotFoundError(BrokerError):
    pass


@dataclass(frozen=True, slots=True)
class OrderRequest:
    client_order_id: str
    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal | None
    stop_price: Decimal | None = None
    _: KW_ONLY
    book: Book
    session_window: MarketSession
    tag: str = ""
    level: int | None = None
    levels: int | None = None
    intent_seq: int | None = None
    funding: tuple[FundingLot, ...] | None = None
    min_notional: Decimal | None = None
    min_price: Decimal | None = None

    expect_body_sha256: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= len(self.client_order_id) <= 36:
            msg = f"client_order_id must be 1..36 chars, got {len(self.client_order_id)}"
            raise InvalidValueError(msg)
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):  # pyright: ignore[reportUnnecessaryIsInstance]
            msg = f"quantity must be an int number of shares, got {self.quantity!r}"
            raise InvalidValueError(msg)
        if self.limit_price is not None:
            parse_price(self.limit_price, field="limit_price")
        if self.stop_price is not None:
            parse_price(self.stop_price, field="stop_price")
        if self.funding is not None and self.side is not Side.BUY:
            msg = f"{self.client_order_id}: only a buy carries funding lots"
            raise InvalidValueError(msg)
        if self.min_notional is not None and self.side is not Side.BUY:
            msg = f"{self.client_order_id}: only a buy carries min_notional"
            raise InvalidValueError(msg)
        if self.min_price is not None and self.side is not Side.SELL:
            msg = f"{self.client_order_id}: only a sell carries min_price"
            raise InvalidValueError(msg)


@dataclass(frozen=True, slots=True)
class PlaceResult:
    outcome: PlaceOutcome
    broker_order_id: str | None = None
    code: str | None = None

    sent_body_sha256: str | None = None

    def __post_init__(self) -> None:
        accepted = self.outcome is PlaceOutcome.ACCEPTED
        if accepted != (self.broker_order_id is not None) or (not accepted and not self.code):
            msg = f"inconsistent {self.outcome} result: id={self.broker_order_id} code={self.code}"
            raise InvalidValueError(msg)


@dataclass(frozen=True, slots=True)
class FillBasis:
    symbol: str
    bar_end: datetime
    ingest_seq: int
    judge_seq: int | None = None


@dataclass(frozen=True, slots=True)
class BrokerExecution:
    filled_quantity: Decimal = Decimal(0)
    filled_amount: Decimal = Decimal(0)
    fee: Decimal = Decimal(0)
    tax: Decimal = Decimal(0)
    average_price: Decimal | None = None
    settlement_date: date | None = None
    last_filled_at: datetime | None = None
    fill_key: str | None = None
    basis: FillBasis | None = None

    reported: bool = True


@dataclass(frozen=True, slots=True)
class BrokerOrder:
    broker_order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    limit_price: Decimal | None
    status: str
    ordered_at: datetime
    execution: BrokerExecution
    close_reason: str | None = None

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES


@dataclass(frozen=True, slots=True)
class OrderQuery:
    open: bool
    symbol: str | None = None
    from_date: date | None = None
    to_date: date | None = None

    def covers(self, ordered_at: datetime) -> bool:

        day = ordered_at.astimezone(_KST).date()
        return (self.from_date is None or self.from_date <= day) and (
            self.to_date is None or day <= self.to_date
        )


@dataclass(frozen=True, slots=True)
class Position:
    symbol: str
    quantity: Decimal
    average_price: Decimal


@runtime_checkable
class Broker(Protocol):
    async def place(self, request: OrderRequest) -> PlaceResult: ...

    async def cancel(self, broker_order_id: str) -> PlaceResult: ...

    async def get_order(self, broker_order_id: str) -> BrokerOrder: ...

    async def list_orders(self, query: OrderQuery) -> tuple[BrokerOrder, ...]: ...

    async def positions(self) -> tuple[Position, ...]: ...

    async def buying_power(self) -> Decimal: ...

    async def sellable(self, symbol: str) -> Decimal: ...
