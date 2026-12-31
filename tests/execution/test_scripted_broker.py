import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from money_maker.core.clock import ManualClock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import (
    BrokerOrderStatus,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    Position,
)
from money_maker.execution.scripted_broker import (
    HTTP_409,
    HTTP_422,
    HTTP_429,
    NOT_SENT,
    UNKNOWN_LOST,
    UNKNOWN_STORED,
    ScriptedBroker,
    WriteStep,
)
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side

D = Decimal


def broker(
    place_steps: tuple[WriteStep, ...] = (), cancel_steps: tuple[WriteStep, ...] = ()
) -> ScriptedBroker:
    return ScriptedBroker(
        ManualClock(datetime(2026, 12, 10, 15, 30, tzinfo=UTC)),
        cash=D(1000),
        holdings=(Position("SOXL", D(10), D(10)),),
        place_steps=place_steps,
        cancel_steps=cancel_steps,
    )


def order(key: str = "k1", side: Side = Side.BUY, qty: int = 5, limit: str = "10") -> OrderRequest:
    return OrderRequest(
        client_order_id=key,
        symbol="SOXL",
        side=side,
        quantity=qty,
        limit_price=D(limit),
        book=Book.CORE,
        session_window=MarketSession.REGULAR,
    )


def test_each_step_is_used_once_in_order() -> None:
    async def scenario() -> None:
        scripted = broker(place_steps=(HTTP_429, NOT_SENT))
        first = await scripted.place(order("a"))
        second = await scripted.place(order("b"))
        third = await scripted.place(order("c"))
        assert [(r.outcome, r.code) for r in (first, second)] == [
            (PlaceOutcome.REJECTED, "rate_limited"),
            (PlaceOutcome.NOT_SENT, "injected-not-sent"),
        ]
        assert third.outcome is PlaceOutcome.ACCEPTED
        assert len(await scripted.list_orders(OrderQuery(open=True))) == 1

    asyncio.run(scenario())


def test_unknown_lost_leaves_no_order_and_unknown_stored_leaves_one() -> None:
    async def scenario() -> None:
        lost = broker(place_steps=(UNKNOWN_LOST,))
        assert (await lost.place(order())).outcome is PlaceOutcome.UNKNOWN
        assert await lost.list_orders(OrderQuery(open=True)) == ()
        stored = broker(place_steps=(UNKNOWN_STORED,))
        assert (await stored.place(order())).outcome is PlaceOutcome.UNKNOWN
        assert len(await stored.list_orders(OrderQuery(open=True))) == 1

        again = await stored.place(replace(order(), expect_body_sha256="ab" * 32))
        assert again.outcome is PlaceOutcome.ACCEPTED
        assert len(await stored.list_orders(OrderQuery(open=True))) == 1

    asyncio.run(scenario())


def test_409_and_422_are_unknown_and_the_first_order_with_the_key_exists() -> None:
    async def scenario() -> None:
        busy = broker(place_steps=(HTTP_409,))
        result = await busy.place(order())
        assert (result.outcome, result.code) == (PlaceOutcome.UNKNOWN, "request-in-progress")
        assert len(await busy.list_orders(OrderQuery(open=True))) == 1
        conflict = broker(place_steps=(HTTP_422,))
        result = await conflict.place(order())
        assert (result.outcome, result.code) == (PlaceOutcome.UNKNOWN, "idempotency_conflict")
        assert len(await conflict.list_orders(OrderQuery(open=True))) == 1

    asyncio.run(scenario())


def test_a_resend_can_get_409_twice_and_then_the_accepted_result() -> None:

    async def scenario() -> None:
        scripted = broker(place_steps=(UNKNOWN_STORED, HTTP_409, HTTP_409))
        codes = [(await scripted.place(order())).code for _ in range(3)]
        assert codes == ["injected-unknown", "request-in-progress", "request-in-progress"]
        again = await scripted.place(order())
        assert again.outcome is PlaceOutcome.ACCEPTED
        assert len(await scripted.list_orders(OrderQuery(open=True))) == 1

    asyncio.run(scenario())


def test_a_resend_can_be_lost_or_stopped_before_it_is_sent() -> None:

    async def scenario() -> None:
        scripted = broker(place_steps=(UNKNOWN_STORED, UNKNOWN_LOST, NOT_SENT))
        await scripted.place(order())
        lost = await scripted.place(order())
        assert (lost.outcome, lost.code) == (PlaceOutcome.UNKNOWN, "injected-unknown")
        stopped = await scripted.place(order())
        assert stopped.outcome is PlaceOutcome.NOT_SENT
        assert (await scripted.place(order())).outcome is PlaceOutcome.ACCEPTED
        assert len(await scripted.list_orders(OrderQuery(open=True))) == 1

    asyncio.run(scenario())


def test_the_same_key_with_another_body_is_unknown_and_compares_four_fields() -> None:

    async def scenario() -> None:
        scripted = broker()
        await scripted.place(order())
        other = await scripted.place(order(qty=4))
        assert (other.outcome, other.code) == (PlaceOutcome.UNKNOWN, "idempotency_conflict")
        same = replace(order(), book=Book.SWING, tag="other", intent_seq=9)
        assert (await scripted.place(same)).outcome is PlaceOutcome.ACCEPTED

    asyncio.run(scenario())


def test_the_order_list_filters_by_the_kst_date_of_the_order_time() -> None:

    async def scenario() -> None:
        scripted = broker()
        await scripted.place(order())
        kst_day = date(2026, 12, 11)
        both = OrderQuery(open=True, from_date=kst_day, to_date=kst_day)
        assert len(await scripted.list_orders(both)) == 1
        assert await scripted.list_orders(OrderQuery(open=True, to_date=date(2026, 12, 10))) == ()
        assert await scripted.list_orders(OrderQuery(open=True, from_date=date(2026, 12, 12))) == ()

    asyncio.run(scenario())


def test_a_delay_waits_before_the_answer() -> None:
    async def scenario() -> None:
        slow = broker(place_steps=(WriteStep(PlaceOutcome.REJECTED, "slow", delay_seconds=0.2),))
        started = asyncio.get_running_loop().time()
        await slow.place(order())
        assert asyncio.get_running_loop().time() - started >= 0.19

    asyncio.run(scenario())


def test_a_partial_fill_is_cumulative_and_the_rest_fills_later() -> None:
    async def scenario() -> None:
        scripted = broker()
        result = await scripted.place(order(qty=5))
        assert result.broker_order_id is not None
        oid = result.broker_order_id
        scripted.fill(oid, D(2), D(10))
        part = await scripted.get_order(oid)
        assert (part.status, part.execution.filled_quantity) == ("PARTIAL_FILLED", 2)
        assert part.is_open
        assert part.execution.fill_key == f"{oid}:2"
        scripted.fill(oid, D(3), D(12))
        done = await scripted.get_order(oid)
        assert (done.status, done.execution.filled_quantity) == ("FILLED", 5)
        assert done.execution.average_price == D("11.2")
        assert done.execution.fill_key == f"{oid}:5"
        with pytest.raises(InvalidValueError):
            scripted.fill(oid, D(1), D(10))

    asyncio.run(scenario())


def test_cancel_rejected_and_unknown_status_strings_can_be_forced() -> None:
    async def scenario() -> None:
        scripted = broker()
        oid = (await scripted.place(order())).broker_order_id
        assert oid is not None
        scripted.set_status(oid, BrokerOrderStatus.CANCEL_REJECTED)
        assert (await scripted.get_order(oid)).status == "CANCEL_REJECTED"
        assert not (await scripted.get_order(oid)).is_open
        scripted.set_status(oid, "WARMING_UP")
        assert (await scripted.get_order(oid)).status == "WARMING_UP"

    asyncio.run(scenario())


def test_a_stored_unknown_cancel_cancels_the_order_but_the_caller_sees_unknown() -> None:
    async def scenario() -> None:
        scripted = broker(cancel_steps=(UNKNOWN_STORED,))
        oid = (await scripted.place(order())).broker_order_id
        assert oid is not None
        assert (await scripted.cancel(oid)).outcome is PlaceOutcome.UNKNOWN
        assert (await scripted.get_order(oid)).status == "CANCELED"

    asyncio.run(scenario())


def test_orders_beyond_the_account_are_rejected() -> None:
    async def scenario() -> None:
        scripted = broker()
        too_dear = await scripted.place(order(qty=500, limit="10"))
        assert (too_dear.outcome, too_dear.code) == (
            PlaceOutcome.REJECTED,
            "insufficient-buying-power",
        )
        too_many = await scripted.place(order("k2", Side.SELL, qty=11))
        assert too_many.code == "insufficient-sellable"
        no_price = await scripted.place(replace(order("k3"), limit_price=None))
        assert no_price.code == "limit-price-required"

    asyncio.run(scenario())


def test_a_step_cannot_script_a_success() -> None:
    with pytest.raises(InvalidValueError):
        WriteStep(PlaceOutcome.ACCEPTED, "x")
    with pytest.raises(InvalidValueError):
        WriteStep(PlaceOutcome.REJECTED, "x", stored=True)
