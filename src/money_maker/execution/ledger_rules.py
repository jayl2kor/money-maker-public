import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import DECIMAL_CONTEXT, parse_amount, parse_price
from money_maker.execution.ledger import (
    TRADABLE_SYMBOLS,
    USD,
    USD_UNSETTLED,
    EntryKind,
    FillRecord,
    FillSource,
    IllegalTransitionError,
    LedgerEntry,
    LedgerRuleError,
    NewOrder,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.matching.books import Book, BookTransfer
from money_maker.matching.cost_basis import bought_cost, released_cost
from money_maker.matching.market import Side

S = OrderState

ALLOWED_TRANSITIONS = frozenset(
    {
        (S.INTENDED, S.SENDING),
        (S.INTENDED, S.DISCARDED),
        (S.SENDING, S.ACCEPTED),
        (S.SENDING, S.REJECTED),
        (S.SENDING, S.NOT_SENT),
        (S.SENDING, S.UNKNOWN),
        (S.UNKNOWN, S.ACCEPTED),
        (S.UNKNOWN, S.NOT_RECEIVED),
        (S.ACCEPTED, S.PARTIALLY_FILLED),
        (S.ACCEPTED, S.FILLED),
        (S.ACCEPTED, S.CANCELED),
        (S.ACCEPTED, S.EXPIRED),
        (S.ACCEPTED, S.REJECTED),
        (S.PARTIALLY_FILLED, S.FILLED),
        (S.PARTIALLY_FILLED, S.CANCELED),
        (S.PARTIALLY_FILLED, S.EXPIRED),
    }
)

TERMINAL_STATES = frozenset(
    {S.FILLED, S.CANCELED, S.EXPIRED, S.REJECTED, S.NOT_SENT, S.NOT_RECEIVED, S.DISCARDED}
)
_CANCEL_TOOK_EFFECT = frozenset({S.CANCELED, S.EXPIRED})
_MAX_QUANTITY_SCALE = 6
_SHA256_LENGTH = 64
_HEX = frozenset("0123456789abcdef")
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class LedgerLine:
    book: Book
    asset: str
    quantity_delta: Decimal
    cost_delta: Decimal | None
    kind: EntryKind
    lot_fill_id: uuid.UUID | None = None
    cost_after: Decimal | None = None
    decision_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class LotBalance:
    lot_fill_id: uuid.UUID
    amount: Decimal


@dataclass(frozen=True, slots=True)
class BookPosition:
    cash: Decimal
    lots: tuple[LotBalance, ...]
    held_quantity: Decimal
    held_cost: Decimal


def kept_body_sha256(order: OrderRecord, new_state: OrderState, given: str | None) -> str | None:

    if given is None:
        return order.sent_body_sha256
    if new_state is OrderState.NOT_SENT:
        msg = f"a not_sent order carries no sent_body_sha256 ({order.order_id})"
        raise LedgerRuleError(msg)
    if len(given) != _SHA256_LENGTH or not set(given) <= _HEX:
        msg = f"sent_body_sha256 must be 64 lowercase hex characters ({order.order_id})"
        raise InvalidValueError(msg)
    if order.sent_body_sha256 is not None and order.sent_body_sha256 != given:
        msg = f"sent_body_sha256 of order {order.order_id} is write-once"
        raise LedgerRuleError(msg)
    return given


def check_transition(order: OrderRecord, new_state: OrderState) -> None:
    if new_state != order.state and (order.state, new_state) not in ALLOWED_TRANSITIONS:
        msg = f"illegal order state transition {order.state} -> {new_state} ({order.order_id})"
        raise IllegalTransitionError(msg)


def cancel_row_end(target_state: OrderState) -> OrderState | None:

    if target_state in _CANCEL_TOOK_EFFECT:
        return S.FILLED
    return S.EXPIRED if target_state in TERMINAL_STATES else None


def cancel_row_code(target_state: OrderState) -> str:

    return f"target_{target_state.value}"


def closing_cancel_rows(
    target: OrderRecord, new_state: OrderState, orders: Iterable[OrderRecord]
) -> tuple[tuple[OrderRecord, OrderState], ...]:

    end = cancel_row_end(new_state)
    if end is None or target.kind is not OrderKind.CREATE or new_state == target.state:
        return ()
    return tuple(
        (o, end)
        for o in orders
        if o.kind is OrderKind.CANCEL
        and o.target_order_id == target.order_id
        and o.state is S.ACCEPTED
    )


def late_cancel_row_end(
    row: OrderRecord, new_state: OrderState, target_state: OrderState | None
) -> tuple[OrderState, str] | None:

    if row.kind is not OrderKind.CANCEL or new_state is not S.ACCEPTED or target_state is None:
        return None
    end = cancel_row_end(target_state)
    return None if end is None else (end, cancel_row_code(target_state))


def stale_cancel_rows(
    orders: Iterable[OrderRecord],
) -> tuple[tuple[OrderRecord, OrderState, str], ...]:

    listed = tuple(orders)
    states = {o.order_id: o.state for o in listed}
    found: list[tuple[OrderRecord, OrderState, str]] = []
    for row in listed:
        if row.kind is not OrderKind.CANCEL or row.state is not S.ACCEPTED:
            continue
        target_state = states.get(row.target_order_id) if row.target_order_id else None
        end = None if target_state is None else cancel_row_end(target_state)
        if target_state is not None and end is not None:
            found.append((row, end, cancel_row_code(target_state)))
    return tuple(found)


def validate_new_order(order: NewOrder) -> None:

    if not 1 <= len(order.client_order_id) <= 36:
        msg = f"client_order_id must be 1..36 chars: {order.client_order_id!r}"
        raise InvalidValueError(msg)
    if order.symbol not in TRADABLE_SYMBOLS:
        msg = f"symbol {order.symbol!r} is not tradable"
        raise InvalidValueError(msg)
    if (order.kind is OrderKind.CANCEL) != (order.target_order_id is not None):
        msg = "a cancel order needs a target order, a create order must not have one"
        raise InvalidValueError(msg)
    if order.kind is OrderKind.CREATE:
        if order.quantity is None:
            msg = "a create order needs a quantity"
            raise InvalidValueError(msg)
        _check_whole_shares(order.quantity)
        _check_prices(order)
    _check_terms(order)


def _check_terms(order: NewOrder) -> None:

    is_buy = order.side is Side.BUY
    problems = (
        (order.funding is not None and not is_buy, "funding lots need a buy"),
        (order.min_notional is not None and not is_buy, "min_notional needs a buy"),
        (order.min_price is not None and is_buy, "min_price needs a sell"),
        (order.min_notional is not None and order.min_notional < 0, "min_notional < 0"),
        (order.min_price is not None and order.min_price < 0, "min_price < 0"),
        (order.level is not None and order.level < 1, "level < 1"),
        (order.levels is not None and order.levels < 1, "levels < 1"),
        (
            order.level is not None and order.levels is not None and order.level > order.levels,
            "level above levels",
        ),
        (order.intent_seq is not None and order.intent_seq < 1, "intent_seq < 1"),
    )
    for failed, message in problems:
        if failed:
            msg = f"order {order.order_id}: {message}"
            raise InvalidValueError(msg)


def check_cancel_book(order: NewOrder, target: OrderRecord) -> None:

    if order.book is not target.book:
        msg = f"cancel {order.order_id} book {order.book} differs from target book {target.book}"
        raise InvalidValueError(msg)


def _check_prices(order: NewOrder) -> None:

    has_limit, has_stop = order.limit_price is not None, order.stop_price is not None
    valid = has_limit and not has_stop if order.side is Side.BUY else has_limit != has_stop
    if not valid:
        msg = "a create buy needs a limit price; a create sell exactly one of limit or stop price"
        raise InvalidValueError(msg)
    if order.limit_price is not None:
        parse_price(order.limit_price, field="limit_price")
    if order.stop_price is not None:
        parse_price(order.stop_price, field="stop_price")


def _check_whole_shares(quantity: Decimal) -> None:
    value = parse_amount(quantity, field="quantity")
    if value <= 0 or value != value.to_integral_value():
        msg = f"new orders are whole positive shares (FR-O7), got {value}"
        raise InvalidValueError(msg)


def state_after_fill(order: OrderRecord, filled_before: Decimal, fill_quantity: Decimal) -> S:

    if order.quantity is None or order.kind is not OrderKind.CREATE:
        msg = f"order {order.order_id} cannot be filled"
        raise LedgerRuleError(msg)
    cumulative = filled_before + fill_quantity
    if cumulative > order.quantity:
        msg = f"fills {cumulative} exceed order quantity {order.quantity} ({order.order_id})"
        raise LedgerRuleError(msg)
    return S.FILLED if cumulative == order.quantity else S.PARTIALLY_FILLED


def validate_fill(fill: FillRecord) -> None:
    if fill.quantity <= 0 or fill.amount < 0 or fill.avg_price <= 0:
        msg = f"fill {fill.fill_id}: quantity and price must be positive, amount >= 0"
        raise InvalidValueError(msg)
    if fill.fee < 0 or fill.tax < 0:
        msg = f"fill {fill.fill_id}: fee and tax must be >= 0"
        raise InvalidValueError(msg)
    if fill.source is FillSource.PAPER and fill.basis is None:
        msg = f"paper fill {fill.fill_id} needs its basis (symbol, bar end, ingest seq; FR-P5)"
        raise InvalidValueError(msg)


def check_fill_order(order: OrderRecord, fill: FillRecord) -> None:

    if fill.settle_date is not None and order.side is not Side.SELL:
        msg = f"fill {fill.fill_id}: only a sell fill has a settlement date"
        raise InvalidValueError(msg)
    if fill.settle_date is None and order.side is Side.SELL:
        msg = f"sell fill {fill.fill_id}: needs the settlement date of the lot it makes"
        raise InvalidValueError(msg)
    if order.side is Side.SELL and fill.amount <= DECIMAL_CONTEXT.add(fill.fee, fill.tax):
        msg = (
            f"sell fill {fill.fill_id}: proceeds {fill.amount} do not exceed"
            f" fee {fill.fee} + tax {fill.tax}"
        )
        raise LedgerRuleError(msg)


def fill_lines(
    order: OrderRecord, fill: FillRecord, position: BookPosition
) -> tuple[LedgerLine, ...]:
    if order.side is Side.BUY:
        return _buy_lines(order, fill, position)
    if fill.quantity > position.held_quantity:
        msg = f"sell fill {fill.quantity} {order.symbol} exceeds holding {position.held_quantity}"
        raise LedgerRuleError(msg)
    released = released_cost(position.held_quantity, position.held_cost, fill.quantity)
    book, lot = order.book, fill.fill_id
    return _nonzero(
        LedgerLine(
            book,
            order.symbol,
            -fill.quantity,
            -released,
            EntryKind.FILL_SELL,
            cost_after=position.held_cost - released,
        ),
        LedgerLine(book, USD_UNSETTLED, fill.amount, None, EntryKind.FILL_SELL, lot),
        LedgerLine(book, USD_UNSETTLED, -fill.fee, None, EntryKind.FEE, lot),
        LedgerLine(book, USD_UNSETTLED, -fill.tax, None, EntryKind.TAX, lot),
    )


def _buy_lines(
    order: OrderRecord, fill: FillRecord, position: BookPosition
) -> tuple[LedgerLine, ...]:
    total = fill.amount + fill.fee + fill.tax
    lines = _spend(order.book, total, position.cash, position.lots)
    cost_after = bought_cost(position.held_cost, fill.amount, fill.fee, fill.tax)
    lines.append(
        LedgerLine(
            order.book,
            order.symbol,
            fill.quantity,
            total,
            EntryKind.FILL_BUY,
            cost_after=cost_after,
        )
    )
    return _nonzero(*lines)


def _spend(
    book: Book, amount: Decimal, cash: Decimal, lots: tuple[LotBalance, ...]
) -> list[LedgerLine]:

    kind = EntryKind.FILL_BUY
    settled = min(cash, amount)
    lines = [LedgerLine(book, USD, -settled, None, kind)]
    remaining = amount - settled
    for lot in lots:
        used = min(lot.amount, remaining)
        if used:
            lines.append(LedgerLine(book, USD_UNSETTLED, -used, None, kind, lot.lot_fill_id))
        remaining -= used
    if remaining > 0:
        msg = f"buy {amount} exceeds the {book} book's settled cash and unsettled lots"
        raise LedgerRuleError(msg)
    return lines


def settlement_lines(book: Book, lots: tuple[LotBalance, ...]) -> tuple[LedgerLine, ...]:

    if not lots:
        msg = "a settlement names at least one lot"
        raise InvalidValueError(msg)
    lines: list[LedgerLine] = []
    for lot in lots:
        if lot.amount <= 0:
            msg = f"lot {lot.lot_fill_id} of {book} has nothing left to settle"
            raise LedgerRuleError(msg)
        lines.append(
            LedgerLine(
                book, USD_UNSETTLED, -lot.amount, None, EntryKind.SETTLEMENT, lot.lot_fill_id
            )
        )
        lines.append(LedgerLine(book, USD, lot.amount, None, EntryKind.SETTLEMENT, lot.lot_fill_id))
    return tuple(lines)


def book_transfer_lines(
    transfer: BookTransfer, sender_cash: Decimal, decision_id: uuid.UUID
) -> tuple[LedgerLine, ...]:

    if transfer.amount > sender_cash:
        msg = f"transfer {transfer.amount} exceeds {transfer.source} settled cash {sender_cash}"
        raise LedgerRuleError(msg)
    kind = EntryKind.BOOK_TRANSFER
    return (
        LedgerLine(transfer.source, USD, -transfer.amount, None, kind, decision_id=decision_id),
        LedgerLine(transfer.target, USD, transfer.amount, None, kind, decision_id=decision_id),
    )


def transfer_lines(
    book: Book, asset: str, quantity: Decimal, cost: Decimal | None, held_cost: Decimal
) -> tuple[LedgerLine, ...]:
    if asset != USD and asset not in TRADABLE_SYMBOLS:
        msg = f"transfer-in takes settled USD or shares, not {asset!r}"
        raise InvalidValueError(msg)
    if parse_amount(quantity, field="quantity") <= 0:
        msg = f"transfer-in quantity must be positive, got {quantity}"
        raise InvalidValueError(msg)
    exponent = quantity.as_tuple().exponent
    if isinstance(exponent, int) and -exponent > _MAX_QUANTITY_SCALE:
        msg = f"quantity {quantity} has more than {_MAX_QUANTITY_SCALE} decimals"
        raise InvalidValueError(msg)
    is_symbol = asset in TRADABLE_SYMBOLS
    if is_symbol != (cost is not None) or (cost is not None and cost < 0):
        msg = "a share transfer-in needs a cost >= 0; a cash transfer-in has none"
        raise InvalidValueError(msg)
    after = held_cost + cost if cost is not None else None
    return (LedgerLine(book, asset, quantity, cost, EntryKind.TRANSFER_IN, cost_after=after),)


def _nonzero(*lines: LedgerLine) -> tuple[LedgerLine, ...]:
    return tuple(line for line in lines if line.quantity_delta != _ZERO)


def balance_after(quantity: Decimal, cost: Decimal, line: LedgerLine) -> tuple[Decimal, Decimal]:

    new_cost = (
        line.cost_after
        if line.cost_after is not None
        else DECIMAL_CONTEXT.add(cost, line.cost_delta or _ZERO)
    )
    return DECIMAL_CONTEXT.add(quantity, line.quantity_delta), new_cost


def open_lots(entries: Iterable[LedgerEntry], book: Book) -> tuple[LotBalance, ...]:

    totals: dict[uuid.UUID, Decimal] = {}
    for entry in entries:
        if entry.book is book and entry.asset == USD_UNSETTLED and entry.lot_fill_id:
            totals[entry.lot_fill_id] = DECIMAL_CONTEXT.add(
                totals.get(entry.lot_fill_id, _ZERO), entry.quantity_delta
            )
    return tuple(LotBalance(lot, amount) for lot, amount in totals.items() if amount != _ZERO)
