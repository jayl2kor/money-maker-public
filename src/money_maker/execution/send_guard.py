import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from types import TracebackType
from typing import Final, Self

from money_maker.core.errors import MoneyMakerError
from money_maker.execution.broker import PlaceOutcome, PlaceResult
from money_maker.execution.ledger import EventCause, Ledger, OrderState

SEND_EXCEPTION: Final = "send_exception"
_LOG: Final = logging.getLogger(__name__)


class DetachedWriteError(MoneyMakerError):
    pass


class PendingWrites:
    def __init__(self, session_id: uuid.UUID | None = None) -> None:
        self._session_id = session_id
        self._tasks: dict[asyncio.Future[None], uuid.UUID] = {}
        self._failed: dict[uuid.UUID, BaseException] = {}

    def hold(self, task: "asyncio.Future[None]", order_id: uuid.UUID) -> None:
        self._tasks[task] = order_id
        task.add_done_callback(self._done)

    def forget(self, task: "asyncio.Future[None]", order_id: uuid.UUID) -> None:

        _ = self._tasks.pop(task, None)
        _ = self._failed.pop(order_id, None)

    def _done(self, task: "asyncio.Future[None]") -> None:
        order_id = self._tasks.pop(task, None)
        if order_id is None:
            return
        if task.cancelled():
            self._failed[order_id] = asyncio.CancelledError("result write cancelled")
        elif (error := task.exception()) is not None:
            self._failed[order_id] = error

    @property
    def count(self) -> int:

        return len(self._tasks)

    @property
    def failed(self) -> tuple[uuid.UUID, ...]:

        return tuple(self._failed)

    def clear(self, order_id: uuid.UUID) -> None:

        _ = self._failed.pop(order_id, None)

    async def settle(self) -> None:

        pending = list(self._tasks)
        if pending:
            _ = await asyncio.wait(pending)
            for task in pending:
                self._done(task)
        if self._failed:
            order_id, first = next(iter(self._failed.items()))
            where = f" of session {self._session_id}" if self._session_id else ""
            msg = (
                f"{len(self._failed)} result write(s){where} failed (first: order {order_id}: "
                f"{first!r}); nothing new is sent until the order is reconciled"
            )
            raise DetachedWriteError(msg) from first


class AccountSerial:
    def __init__(self, session_id: uuid.UUID | None = None) -> None:
        self.writes = PendingWrites(session_id)
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> Self:
        await self._lock.acquire()
        try:
            await self.writes.settle()
        except BaseException:
            self._lock.release()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._lock.release()


SENT: Final = {
    PlaceOutcome.ACCEPTED: OrderState.ACCEPTED,
    PlaceOutcome.REJECTED: OrderState.REJECTED,
    PlaceOutcome.NOT_SENT: OrderState.NOT_SENT,
    PlaceOutcome.UNKNOWN: OrderState.UNKNOWN,
}


def _log_failure(order_id: uuid.UUID) -> Callable[["asyncio.Future[None]"], None]:

    def log(task: "asyncio.Future[None]") -> None:
        if task.cancelled():
            _LOG.warning("order %s: ledger write cancelled before it ended", order_id)
        elif (error := task.exception()) is not None:
            _LOG.error("order %s: shielded ledger write failed", order_id, exc_info=error)

    return log


async def _shielded(
    order_id: uuid.UUID,
    write: Awaitable[None],
    writes: PendingWrites | None = None,
    *,
    caller_sees_failure: bool = True,
) -> None:

    task = asyncio.ensure_future(write)
    task.add_done_callback(_log_failure(order_id))
    if writes is not None:
        writes.hold(task, order_id)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        raise
    except BaseException:
        if writes is not None and caller_sees_failure:
            writes.forget(task, order_id)
        raise


async def send_and_record(
    ledger: Ledger,
    order_id: uuid.UUID,
    call: Callable[[], Awaitable[PlaceResult]],
    *,
    at: datetime,
    writes: PendingWrites | None = None,
) -> OrderState:

    try:
        result = await call()
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await _shielded(
                order_id,
                ledger.transition(
                    order_id,
                    OrderState.UNKNOWN,
                    cause=EventCause.SEND_RESULT,
                    at=at,
                    broker_code=SEND_EXCEPTION,
                ),
                writes,
                caller_sees_failure=False,
            )
        raise
    except Exception:
        _LOG.error("send of order %s raised; recorded as unknown", order_id, exc_info=True)
        result = PlaceResult(PlaceOutcome.UNKNOWN, code=SEND_EXCEPTION)
    state = SENT[result.outcome]
    await _shielded(
        order_id,
        ledger.transition(
            order_id,
            state,
            cause=EventCause.SEND_RESULT,
            at=at,
            broker_order_id=result.broker_order_id,
            broker_code=result.code,
            sent_body_sha256=None if state is OrderState.NOT_SENT else result.sent_body_sha256,
        ),
        writes,
    )
    return state
