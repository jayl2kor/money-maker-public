import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from money_maker.execution.broker import PlaceOutcome, PlaceResult
from money_maker.execution.ledger import (
    ConcurrentSendError,
    EventCause,
    NewOrder,
    OrderState,
)
from money_maker.execution.send_guard import AccountSerial, DetachedWriteError, send_and_record
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side
from money_maker.replay.in_memory_ledger import InMemoryLedger
from money_maker.replay.runner import seed

SESSION = uuid.UUID(int=7)
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)


class GatedLedger(InMemoryLedger):
    def __init__(self, *, fail_on: OrderState | None = None) -> None:
        super().__init__()
        self.fail_on = fail_on
        self.began = asyncio.Event()
        self.release = asyncio.Event()
        self.journal: list[str] = []

    async def transition(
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
        if new_state is OrderState.SENDING:
            await super().transition(order_id, new_state, cause=cause, at=at)
            self.journal.append(f"{order_id.int}:sending")
            return
        self.began.set()
        await self.release.wait()
        if new_state is self.fail_on:
            raise RuntimeError("ledger down")
        await super().transition(
            order_id,
            new_state,
            cause=cause,
            at=at,
            broker_order_id=broker_order_id,
            broker_code=broker_code,
            sent_body_sha256=sent_body_sha256,
        )
        self.journal.append(f"{order_id.int}:{new_state.value}")


async def _sending(ledger: InMemoryLedger, n: int) -> uuid.UUID:
    oid = uuid.UUID(int=n)
    await ledger.record_intent(
        NewOrder(
            order_id=oid,
            session_id=SESSION,
            client_order_id=str(oid),
            symbol="SOXL",
            side=Side.BUY,
            quantity=Decimal(1),
            limit_price=Decimal(10),
            session_window=MarketSession.REGULAR,
            intended_at=T0,
            book=Book.CORE,
        )
    )
    await ledger.transition(oid, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
    return oid


async def _accepted() -> PlaceResult:
    return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id="b-1")


async def _cancelled_in_its_write(
    ledger: GatedLedger, serial: AccountSerial
) -> tuple[uuid.UUID, asyncio.Task[OrderState]]:

    await seed(ledger, SESSION, Decimal(1000), T0)
    first = await _sending(ledger, 1)
    task = asyncio.ensure_future(
        send_and_record(ledger, first, _accepted, at=T0, writes=serial.writes)
    )
    await ledger.began.wait()
    _ = task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return first, task


def test_without_the_serial_the_next_sending_meets_the_running_write() -> None:

    async def scenario() -> None:
        ledger = GatedLedger()
        serial = AccountSerial()
        _ = await _cancelled_in_its_write(ledger, serial)
        with pytest.raises(ConcurrentSendError):
            _ = await _sending(ledger, 2)
        ledger.release.set()
        await serial.writes.settle()

    asyncio.run(scenario())


def test_an_entrant_waits_for_the_detached_write_and_then_may_send() -> None:
    async def scenario() -> list[str]:
        ledger = GatedLedger()
        serial = AccountSerial()
        first, _task = await _cancelled_in_its_write(ledger, serial)
        assert serial.writes.count == 1

        async def next_minute() -> None:
            async with serial:
                _ = await _sending(ledger, 2)

        entering = asyncio.ensure_future(next_minute())
        await asyncio.sleep(0.05)
        assert not entering.done()
        ledger.release.set()
        await asyncio.wait_for(entering, timeout=5)
        assert (await ledger.get_order(first)).state is OrderState.ACCEPTED
        return ledger.journal

    journal = asyncio.run(scenario())
    one, two = (uuid.UUID(int=n).int for n in (1, 2))

    assert journal.index(f"{one}:accepted") < journal.index(f"{two}:sending")


def test_a_detached_write_that_failed_is_sticky_until_the_order_is_cleared() -> None:
    async def scenario() -> None:
        ledger = GatedLedger(fail_on=OrderState.ACCEPTED)
        serial = AccountSerial(SESSION)
        first, _task = await _cancelled_in_its_write(ledger, serial)
        ledger.release.set()
        for _ in range(3):
            with pytest.raises(DetachedWriteError, match="ledger down") as caught:
                async with serial:
                    raise AssertionError("nobody enters over a failed write")
            assert str(first) in str(caught.value)
            assert str(SESSION) in str(caught.value)
        assert serial.writes.failed == (first,)
        serial.writes.clear(uuid.UUID(int=99))
        with pytest.raises(DetachedWriteError):
            async with serial:
                raise AssertionError("still failed")
        serial.writes.clear(first)
        async with serial:
            pass

    asyncio.run(scenario())


def test_an_entrant_cancelled_while_it_waits_does_not_cancel_the_detached_write() -> None:

    async def scenario() -> OrderState:
        ledger = GatedLedger()
        serial = AccountSerial()
        first, _task = await _cancelled_in_its_write(ledger, serial)

        async def waiting() -> None:
            async with serial:
                raise AssertionError("cancelled before it enters")

        entering = asyncio.ensure_future(waiting())
        await asyncio.sleep(0.02)
        _ = entering.cancel()
        with pytest.raises(asyncio.CancelledError):
            await entering
        ledger.release.set()
        async with serial:
            _ = await _sending(ledger, 2)
        return (await ledger.get_order(first)).state

    assert asyncio.run(scenario()) is OrderState.ACCEPTED


def test_a_write_failure_the_caller_saw_is_not_kept() -> None:

    async def scenario() -> tuple[int, tuple[uuid.UUID, ...]]:
        ledger = GatedLedger(fail_on=OrderState.ACCEPTED)
        serial = AccountSerial()
        await seed(ledger, SESSION, Decimal(1000), T0)
        oid = await _sending(ledger, 1)
        ledger.release.set()
        with pytest.raises(RuntimeError, match="ledger down"):
            _ = await send_and_record(ledger, oid, _accepted, at=T0, writes=serial.writes)
        async with serial:
            pass
        return serial.writes.count, serial.writes.failed

    assert asyncio.run(scenario()) == (0, ())


def test_a_write_that_ended_well_is_not_kept() -> None:
    async def scenario() -> int:
        ledger = GatedLedger()
        serial = AccountSerial()
        await seed(ledger, SESSION, Decimal(1000), T0)
        oid = await _sending(ledger, 1)
        ledger.release.set()
        state = await send_and_record(ledger, oid, _accepted, at=T0, writes=serial.writes)
        assert state is OrderState.ACCEPTED
        await asyncio.sleep(0)
        return serial.writes.count

    assert asyncio.run(scenario()) == 0


def test_the_critical_section_is_one_at_a_time() -> None:
    async def scenario() -> list[str]:
        serial = AccountSerial()
        seen: list[str] = []

        async def worker(name: str) -> None:
            async with serial:
                seen.append(f"{name} in")
                await asyncio.sleep(0.01)
                seen.append(f"{name} out")

        await asyncio.gather(worker("a"), worker("b"))
        return seen

    seen = asyncio.run(scenario())
    assert seen in (["a in", "a out", "b in", "b out"], ["b in", "b out", "a in", "a out"])
