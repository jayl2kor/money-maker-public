from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from money_maker.execution.broker import BrokerOrder
from money_maker.execution.ledger import OrderKind, OrderRecord

_KST = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True, slots=True)
class MatchWindow:
    before: timedelta = timedelta(seconds=5)
    after: timedelta = timedelta(seconds=120)


def matchable(order: OrderRecord) -> bool:

    return (
        order.kind is OrderKind.CREATE
        and order.quantity is not None
        and order.limit_price is not None
        and order.stop_price is None
    )


def sending_start(order: OrderRecord) -> datetime:

    return order.sending_at or order.intended_at


def list_days(order: OrderRecord) -> tuple[date, date]:

    day = sending_start(order).astimezone(_KST).date()
    return day - timedelta(days=1), day + timedelta(days=1)


def same_terms(a: OrderRecord, b: OrderRecord) -> bool:

    return (
        a.symbol == b.symbol
        and a.side is b.side
        and a.quantity == b.quantity
        and a.limit_price == b.limit_price
    )


def candidates(
    order: OrderRecord,
    listed: Iterable[BrokerOrder],
    linked: frozenset[str],
    window: MatchWindow,
    last_sent: datetime | None = None,
) -> tuple[BrokerOrder, ...]:

    start = sending_start(order)
    low, high = start - window.before, max(start, last_sent or start) + window.after
    found: dict[str, BrokerOrder] = {}
    for candidate in listed:
        if (
            candidate.broker_order_id not in linked
            and candidate.symbol == order.symbol
            and candidate.side is order.side
            and candidate.quantity == order.quantity
            and candidate.limit_price == order.limit_price
            and low <= candidate.ordered_at <= high
        ):
            found.setdefault(candidate.broker_order_id, candidate)
    return tuple(found.values())
