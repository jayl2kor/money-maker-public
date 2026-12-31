import asyncio
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from money_maker.core.ids import new_id
from money_maker.execution.ledger import (
    EventCause,
    FillRecord,
    FillSource,
    LedgerRuleError,
    NewOrder,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_rules import check_fill_order
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side
from money_maker.replay.in_memory_ledger import InMemoryLedger

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
SETTLE = date(2026, 12, 7)


def record(side: Side) -> OrderRecord:
    return OrderRecord(
        order_id=new_id(),
        session_id=new_id(),
        client_order_id="c",
        kind=OrderKind.CREATE,
        target_order_id=None,
        symbol="SOXL",
        side=side,
        quantity=D(2),
        limit_price=D(1),
        session_window=MarketSession.REGULAR,
        state=OrderState.ACCEPTED,
        broker_order_id="b",
        intended_at=T0,
        sending_at=T0,
        expires_at=None,
        decision_id=None,
        book=Book.CORE,
    )


def sale(amount: str, fee: str, tax: str, *, order_id: uuid.UUID | None = None) -> FillRecord:
    return FillRecord(
        new_id(),
        order_id or new_id(),
        "k",
        D(1),
        D(amount),
        D(amount) or D(1),
        D(fee),
        D(tax),
        T0,
        FillSource.BROKER,
        settle_date=SETTLE,
    )


@pytest.mark.parametrize(
    ("amount", "fee", "tax"),
    [("1.00", "0.60", "0.40"), ("1", "1", "0"), ("1", "0", "1"), ("0.5", "0.4", "0.2")],
)
def test_a_sell_whose_proceeds_do_not_exceed_fee_and_tax_is_refused(
    amount: str, fee: str, tax: str
) -> None:
    with pytest.raises(LedgerRuleError, match="proceeds"):
        check_fill_order(record(Side.SELL), sale(amount, fee, tax))


@pytest.mark.parametrize(
    ("amount", "fee", "tax"), [("1.01", "0.60", "0.40"), ("1", "0", "0"), ("0.0000001", "0", "0")]
)
def test_a_sell_whose_proceeds_exceed_fee_and_tax_passes(amount: str, fee: str, tax: str) -> None:
    check_fill_order(record(Side.SELL), sale(amount, fee, tax))


def test_a_buy_is_not_held_to_the_sell_rule() -> None:
    buy = FillRecord(new_id(), new_id(), "k", D(1), D(1), D(1), D(2), D(0), T0, FillSource.BROKER)
    check_fill_order(record(Side.BUY), buy)


def test_the_in_memory_ledger_writes_nothing_for_a_refused_sell() -> None:
    ledger, session = InMemoryLedger(), new_id()

    async def go() -> None:
        await ledger.record_transfer_in(
            session, "SOXL", D(1), cost=D(1), event_id=new_id(), at=T0, book=Book.CORE
        )
        oid = new_id()
        order = NewOrder(
            oid,
            session,
            str(oid),
            "SOXL",
            Side.SELL,
            D(1),
            D(1),
            MarketSession.REGULAR,
            T0,
            book=Book.CORE,
        )
        await ledger.record_intent(order)
        await ledger.transition(oid, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
        await ledger.transition(oid, OrderState.ACCEPTED, cause=EventCause.SEND_RESULT, at=T0)
        before = await ledger.entries(session)
        with pytest.raises(LedgerRuleError, match="proceeds"):
            await ledger.record_fill(sale("1", "0.75", "0.25", order_id=oid), cause=EventCause.POLL)
        assert await ledger.entries(session) == before
        assert await ledger.fills(oid) == ()
        assert (await ledger.get_order(oid)).state is OrderState.ACCEPTED

    asyncio.run(go())
