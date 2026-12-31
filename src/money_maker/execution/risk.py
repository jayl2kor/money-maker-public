from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from enum import StrEnum

from money_maker.core.clock import ensure_utc
from money_maker.matching.books import Book
from money_maker.matching.costs import BPS_DENOMINATOR
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession, Side


class RiskReason(StrEnum):
    SESSION_NOT_RUNNING = "session_not_running"
    MANUAL_STOP = "manual_stop"
    LEDGER_UNWRITABLE = "ledger_unwritable"
    CONTROL_DOWN = "control_down"
    SYMBOL_NOT_ALLOWED = "symbol_not_allowed"
    STALE_DATA = "stale_data"
    OPEN_RECONCILIATION = "open_reconciliation"
    HOLDINGS_MISMATCH = "holdings_mismatch"
    INVALID_QUANTITY = "invalid_quantity"
    NO_REFERENCE_PRICE = "no_reference_price"
    PRICE_OUT_OF_BAND = "price_out_of_band"
    ORDER_NOTIONAL_CAP = "order_notional_cap"
    ORDER_QUANTITY_CAP = "order_quantity_cap"
    SESSION_BUDGET = "session_budget"
    BUYING_POWER = "buying_power"
    SELLABLE = "sellable"
    DAILY_LOSS = "daily_loss"
    ORDER_RATE_MINUTE = "order_rate_minute"
    ORDER_RATE_DAY = "order_rate_day"


@dataclass(frozen=True, slots=True)
class RiskLimits:
    symbols: frozenset[str] = field(default_factory=lambda: frozenset({"SOXL", "SOXS"}))
    max_bar_age: timedelta = timedelta(seconds=45)
    price_band: Decimal = Decimal("0.10")
    order_notional_fraction: Decimal = Decimal("0.30")
    daily_loss_fraction: Decimal = Decimal("0.10")
    max_orders_per_minute: int = 5
    max_orders_per_day: int = 200


@dataclass(frozen=True, slots=True)
class OrderIntent:
    book: Book
    symbol: str
    side: Side
    quantity: int
    limit_price: Decimal | None
    session_window: MarketSession
    stop_price: Decimal | None = None
    tag: str | None = None
    level: int | None = None
    levels: int | None = None
    intent_seq: int | None = None
    funding: tuple[FundingLot, ...] | None = None
    min_notional: Decimal | None = None
    min_price: Decimal | None = None

    @property
    def price(self) -> Decimal | None:
        return self.limit_price if self.limit_price is not None else self.stop_price


@dataclass(frozen=True, slots=True)
class RiskContext:
    now: datetime
    session_running: bool
    manual_stop: bool
    ledger_writable: bool
    last_bar_end: datetime | None
    last_close: Decimal | None
    open_case_symbols: frozenset[str]
    holdings_match: bool
    total_budget: Decimal
    remaining_budget: Decimal
    buying_power: Decimal
    sellable: Decimal
    reserved_sell: Decimal
    fee_bps: Decimal
    daily_loss: Decimal
    baseline_equity: Decimal | None
    orders_last_minute: int
    orders_today: int
    clip_books: frozenset[Book] = frozenset()


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    reason: RiskReason | None = None

    @property
    def passed(self) -> bool:
        return self.reason is None


type _Check = Callable[[OrderIntent, RiskContext, RiskLimits], RiskReason | None]


def _session(_i: OrderIntent, c: RiskContext, _l: RiskLimits) -> RiskReason | None:
    if not c.session_running:
        return RiskReason.SESSION_NOT_RUNNING
    if c.manual_stop:
        return RiskReason.MANUAL_STOP
    return None if c.ledger_writable else RiskReason.LEDGER_UNWRITABLE


def _whitelist(i: OrderIntent, _c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    return None if i.symbol in lim.symbols else RiskReason.SYMBOL_NOT_ALLOWED


def _freshness(_i: OrderIntent, c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    if c.last_bar_end is None:
        return RiskReason.STALE_DATA
    age = ensure_utc(c.now) - ensure_utc(c.last_bar_end)
    return RiskReason.STALE_DATA if not timedelta(0) <= age <= lim.max_bar_age else None


def _reconciliation(i: OrderIntent, c: RiskContext, _l: RiskLimits) -> RiskReason | None:
    return RiskReason.OPEN_RECONCILIATION if i.symbol in c.open_case_symbols else None


def _holdings(_i: OrderIntent, c: RiskContext, _l: RiskLimits) -> RiskReason | None:
    return None if c.holdings_match else RiskReason.HOLDINGS_MISMATCH


def _quantity_and_price(i: OrderIntent, c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    if isinstance(i.quantity, bool) or i.quantity < 1:
        return RiskReason.INVALID_QUANTITY
    if c.last_close is None or c.last_close <= 0:
        return RiskReason.NO_REFERENCE_PRICE
    if i.price is None or abs(i.price - c.last_close) > c.last_close * lim.price_band:
        return RiskReason.PRICE_OUT_OF_BAND
    return None


def _order_size(i: OrderIntent, c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    cap = c.total_budget * lim.order_notional_fraction
    if i.price is None:
        return RiskReason.PRICE_OUT_OF_BAND
    if i.quantity * i.price > cap:
        return RiskReason.ORDER_NOTIONAL_CAP
    if c.last_close is None or c.last_close <= 0:
        return RiskReason.NO_REFERENCE_PRICE
    max_quantity = (cap / c.last_close).to_integral_value(rounding=ROUND_FLOOR)
    return RiskReason.ORDER_QUANTITY_CAP if i.quantity > max_quantity else None


def _buy_funds(i: OrderIntent, c: RiskContext, _l: RiskLimits) -> RiskReason | None:
    if i.side is not Side.BUY or i.price is None:
        return None
    cost = i.quantity * i.price * (1 + c.fee_bps / BPS_DENOMINATOR)
    if cost > c.remaining_budget:
        return RiskReason.SESSION_BUDGET
    if i.book in c.clip_books:
        return None
    return RiskReason.BUYING_POWER if cost > c.buying_power else None


def _sell_quantity(i: OrderIntent, c: RiskContext, _l: RiskLimits) -> RiskReason | None:
    if i.side is not Side.SELL or i.book in c.clip_books:
        return None
    return RiskReason.SELLABLE if i.quantity > c.sellable - c.reserved_sell else None


def _daily_loss(i: OrderIntent, c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    if i.side is not Side.BUY:
        return None
    if c.baseline_equity is None or c.baseline_equity <= 0:
        return RiskReason.DAILY_LOSS
    limit = c.baseline_equity * lim.daily_loss_fraction
    return RiskReason.DAILY_LOSS if c.daily_loss >= limit else None


def _order_rate(_i: OrderIntent, c: RiskContext, lim: RiskLimits) -> RiskReason | None:
    if c.orders_last_minute + 1 > lim.max_orders_per_minute:
        return RiskReason.ORDER_RATE_MINUTE
    return RiskReason.ORDER_RATE_DAY if c.orders_today + 1 > lim.max_orders_per_day else None


CHECKS: tuple[_Check, ...] = (
    _session,
    _whitelist,
    _freshness,
    _reconciliation,
    _holdings,
    _quantity_and_price,
    _order_size,
    _buy_funds,
    _sell_quantity,
    _daily_loss,
    _order_rate,
)


def check_intent(
    intent: OrderIntent, context: RiskContext, limits: RiskLimits | None = None
) -> RiskVerdict:

    active = limits or RiskLimits()
    for check in CHECKS:
        reason = check(intent, context, active)
        if reason is not None:
            return RiskVerdict(reason)
    return RiskVerdict()


def holdings_match(broker: Mapping[str, Decimal], legs: Iterable[tuple[str, Decimal]]) -> bool:

    summed: dict[str, Decimal] = {}
    for symbol, quantity in legs:
        summed[symbol] = summed.get(symbol, Decimal(0)) + quantity
    held = {symbol: q for symbol, q in summed.items() if q != 0}
    return held == {symbol: q for symbol, q in broker.items() if q != 0}


def risk_rejections[K](
    verdicts: Iterable[tuple[K, RiskVerdict]], baseline_unfilled: Collection[K]
) -> tuple[K, ...]:

    return tuple(
        key for key, verdict in verdicts if not verdict.passed and key not in baseline_unfilled
    )
