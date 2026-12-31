from datetime import UTC, datetime
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.core.ids import new_id
from money_maker.execution.ledger import (
    FillRecord,
    FillSource,
    LedgerRuleError,
    NewOrder,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_rules import (
    ALLOWED_TRANSITIONS,
    LotBalance,
    settlement_lines,
    state_after_fill,
    validate_fill,
    validate_new_order,
)
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)


def test_order_state_machine() -> None:
    expected = {
        "intended": {"sending", "discarded"},
        "sending": {"accepted", "rejected", "not_sent", "unknown"},
        "unknown": {"accepted", "not_received"},
        "accepted": {"partially_filled", "filled", "canceled", "expired", "rejected"},
        "partially_filled": {"filled", "canceled", "expired"},
    }
    assert {(a.value, b.value) for a, b in ALLOWED_TRANSITIONS} == {
        (source, dest) for source, targets in expected.items() for dest in targets
    }


def order(**changes: object) -> NewOrder:
    base: dict[str, object] = {
        "order_id": new_id(),
        "session_id": new_id(),
        "client_order_id": "c1",
        "symbol": "SOXL",
        "side": Side.BUY,
        "quantity": D(1),
        "limit_price": D(10),
        "session_window": MarketSession.REGULAR,
        "intended_at": T0,
        "book": Book.CORE,
    }
    return NewOrder(**{**base, **changes})  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "changes",
    [
        {"client_order_id": ""},
        {"client_order_id": "x" * 37},
        {"kind": OrderKind.CANCEL},
        {"target_order_id": new_id()},
        {"limit_price": None},
        {"quantity": None},
        {"limit_price": D(0)},
        {"stop_price": D(9)},
        {"side": Side.SELL, "stop_price": D(9)},
        {"side": Side.SELL, "limit_price": None},
        {"side": Side.SELL, "limit_price": None, "stop_price": D(0)},
    ],
)
def test_invalid_new_orders(changes: dict[str, object]) -> None:
    with pytest.raises(InvalidValueError):
        validate_new_order(order(**changes))


def test_sell_may_carry_a_stop_instead_of_a_limit() -> None:
    validate_new_order(order(side=Side.SELL, limit_price=None, stop_price=D(9)))
    validate_new_order(order(side=Side.SELL))


def test_cancel_order_needs_no_quantity() -> None:
    validate_new_order(
        order(kind=OrderKind.CANCEL, target_order_id=new_id(), quantity=None, limit_price=None)
    )


TEN = D(10)


def record(kind: OrderKind = OrderKind.CREATE, quantity: Decimal | None = TEN) -> OrderRecord:
    return OrderRecord(
        new_id(),
        new_id(),
        "c",
        kind,
        None,
        "SOXL",
        Side.BUY,
        quantity,
        D(10),
        MarketSession.REGULAR,
        OrderState.ACCEPTED,
        "b",
        T0,
        T0,
        None,
        None,
        book=Book.CORE,
    )


def test_state_after_fill() -> None:
    assert state_after_fill(record(), D(0), D(4)) is OrderState.PARTIALLY_FILLED
    assert state_after_fill(record(), D(4), D(6)) is OrderState.FILLED
    with pytest.raises(LedgerRuleError):
        state_after_fill(record(), D(4), D(7))
    with pytest.raises(LedgerRuleError):
        state_after_fill(record(OrderKind.CANCEL, None), D(0), D(1))


@pytest.mark.parametrize(
    ("quantity", "amount", "price", "fee", "tax"),
    [
        ("0", "1", "1", "0", "0"),
        ("1", "-1", "1", "0", "0"),
        ("1", "1", "0", "0", "0"),
        ("1", "1", "1", "-1", "0"),
        ("1", "1", "1", "0", "-1"),
    ],
)
def test_invalid_fills(quantity: str, amount: str, price: str, fee: str, tax: str) -> None:
    fill = FillRecord(
        new_id(),
        new_id(),
        "k",
        D(quantity),
        D(amount),
        D(price),
        D(fee),
        D(tax),
        T0,
        FillSource.BROKER,
    )
    with pytest.raises(InvalidValueError):
        validate_fill(fill)


def test_settlement_needs_a_lot_with_money_left() -> None:
    with pytest.raises(InvalidValueError):
        settlement_lines(Book.CORE, ())
    with pytest.raises(LedgerRuleError):
        settlement_lines(Book.CORE, (LotBalance(new_id(), D(0)),))
