import asyncio
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from money_maker.core.clock import ManualClock
from money_maker.execution.broker import (
    BrokerError,
    BrokerExecution,
    BrokerOrder,
    BrokerOrderStatus,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    PlaceResult,
    Position,
)
from money_maker.execution.ledger import (
    BrokerOrderIdTakenError,
    EventCause,
    NewOrder,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.execution.reconcile import (
    CONFLICT_CODE,
    AlertKind,
    ReconcileAlert,
    ReconcileConfig,
    Reconciler,
    Step,
    StepKind,
)
from money_maker.execution.reconcile_cases import CaseResolution, InMemoryCaseStore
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
from money_maker.execution.shadow_broker import SHADOW_CODE, ShadowBroker
from money_maker.matching.books import Book
from money_maker.matching.market import MarketSession, Side
from money_maker.replay.in_memory_ledger import InMemoryLedger
from money_maker.replay.runner import seed

T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
SHA = "cd" * 32
PRICE = Decimal("10.00")
REJECTED = WriteStep(PlaceOutcome.REJECTED, "invalid_request")
CONNECT_FAILED = WriteStep(PlaceOutcome.NOT_SENT, "connect_failed")
DEADLINE = WriteStep(PlaceOutcome.NOT_SENT, "deadline_exceeded")


class Rig:
    def __init__(
        self,
        *,
        steps: tuple[WriteStep, ...] = (UNKNOWN_LOST,),
        holdings: tuple[Position, ...] = (),
        config: ReconcileConfig | None = None,
        shadow: bool = False,
        may_resend: Callable[[OrderRecord], bool] = lambda _order: True,
        side: Side = Side.BUY,
    ) -> None:
        self.side = side
        self.fail_alerts = False
        self.session = uuid.uuid4()
        self.clock = ManualClock(T0)
        self.ledger = InMemoryLedger()
        self.broker = ScriptedBroker(
            self.clock, cash=Decimal(2500), holdings=holdings, place_steps=steps
        )
        self.cases = InMemoryCaseStore()
        self.alerts: list[ReconcileAlert] = []
        self.reconciler = Reconciler(
            self.ledger,
            ShadowBroker(self.broker) if shadow else self.broker,
            self.cases,
            self.clock,
            self._alert,
            may_resend=may_resend,
            config=config,
        )
        asyncio.run(seed(self.ledger, self.session, Decimal(2500), T0))

    async def _alert(self, alert: ReconcileAlert) -> None:
        if self.fail_alerts:
            raise ConnectionResetError("alert channel down")
        self.alerts.append(alert)

    def send(self, name: str = "o1", *, digest: str | None = None, quantity: int = 4) -> uuid.UUID:

        return asyncio.run(self._send(name, digest, quantity))

    async def _send(self, name: str, digest: str | None, quantity: int) -> uuid.UUID:
        order_id = uuid.uuid4()
        await self.ledger.record_intent(
            NewOrder(
                order_id,
                self.session,
                name,
                "SOXL",
                self.side,
                Decimal(quantity),
                PRICE,
                MarketSession.REGULAR,
                T0,
                book=Book.CORE,
            )
        )
        await self.ledger.transition(order_id, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
        await self.broker.place(replace(self.request(name, quantity), side=self.side))
        await self.ledger.transition(
            order_id,
            OrderState.UNKNOWN,
            cause=EventCause.SEND_RESULT,
            at=T0,
            broker_code="timeout",
            sent_body_sha256=digest,
        )
        return order_id

    @staticmethod
    def request(name: str, quantity: int = 4) -> OrderRequest:
        return OrderRequest(
            name,
            "SOXL",
            Side.BUY,
            quantity,
            PRICE,
            book=Book.CORE,
            session_window=MarketSession.REGULAR,
        )

    def step(self, order_id: uuid.UUID, *, after: timedelta = timedelta(0)) -> Step:
        self.clock.advance(after)
        return asyncio.run(self.reconciler.reconcile_order(order_id))

    def state(self, order_id: uuid.UUID) -> OrderState:
        return asyncio.run(self.ledger.get_order(order_id)).state

    def case_count(self, order_id: uuid.UUID) -> int:
        return len(asyncio.run(self.cases.cases(order_id)))

    def stray(
        self,
        *,
        at: datetime,
        quantity: int = 4,
        broker_order_id: str = "X1",
        side: Side = Side.BUY,
    ) -> None:

        self.broker._store(  # pyright: ignore[reportPrivateUsage]
            BrokerOrder(
                broker_order_id,
                "SOXL",
                side,
                Decimal(quantity),
                PRICE,
                BrokerOrderStatus.PENDING,
                at,
                BrokerExecution(),
            )
        )


def test_a_resend_that_finds_the_stored_order_links_it() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)
    assert rig.state(order) == OrderState.ACCEPTED
    assert rig.alerts == []


def test_a_resend_of_an_order_that_never_arrived_places_it() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)


def test_a_409_is_retried_in_one_second() -> None:
    rig = Rig(steps=(UNKNOWN_STORED, HTTP_409))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.delay) == (StepKind.RETRY, timedelta(seconds=1))
    assert rig.state(order) == OrderState.UNKNOWN


def test_a_422_halts_and_opens_a_case_with_one_alert() -> None:
    rig = Rig(steps=(UNKNOWN_STORED, HTTP_422))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.reason) == (StepKind.HALT, CONFLICT_CODE)
    assert rig.state(order) == OrderState.UNKNOWN
    assert [a.kind for a in rig.alerts] == [AlertKind.HALT]
    again = rig.step(order, after=timedelta(seconds=1))
    assert again.kind is StepKind.HALT
    assert len(rig.alerts) == 1
    (case,) = asyncio.run(rig.cases.cases(order))
    assert len(case.attempts) == 1


def test_a_halt_alerts_even_when_a_case_was_open_already() -> None:
    allowed = {"resend": False}
    rig = Rig(steps=(UNKNOWN_LOST, HTTP_422), may_resend=lambda _order: allowed["resend"])
    order = rig.send()
    rig.stray(at=T0 + timedelta(seconds=10), broker_order_id="X1")
    rig.stray(at=T0 + timedelta(seconds=11), broker_order_id="X2")
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.CASE
    assert [a.kind for a in rig.alerts] == [AlertKind.CASE_OPENED]
    allowed["resend"] = True
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.HALT
    assert [a.kind for a in rig.alerts] == [AlertKind.CASE_OPENED, AlertKind.HALT]


def test_a_rejected_resend_is_no_evidence() -> None:
    rig = Rig(steps=(UNKNOWN_LOST, REJECTED))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert step.kind is StepKind.RETRY
    assert rig.state(order) == OrderState.UNKNOWN


def test_a_rejected_resend_ends_the_resends_of_that_order() -> None:
    rig = Rig(steps=(UNKNOWN_LOST, REJECTED))
    order = rig.send()
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY
    asked: list[str] = []

    async def count(request: OrderRequest) -> PlaceResult:
        asked.append(request.client_order_id)
        return PlaceResult(PlaceOutcome.UNKNOWN, code="timeout")

    rig.broker.place = count  # type: ignore[method-assign]
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY
    assert asked == []


def test_a_failed_gateway_halted_alert_is_tried_again_on_the_next_decision() -> None:

    rig = Rig(steps=(UNKNOWN_LOST, WriteStep(PlaceOutcome.NOT_SENT, "halted")))
    order = rig.send()
    rig.fail_alerts = True
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY
    assert rig.alerts == []
    rig.fail_alerts = False
    assert rig.step(order, after=timedelta(seconds=2)).kind is StepKind.RETRY
    assert [a.kind for a in rig.alerts] == [AlertKind.GATEWAY_HALTED]
    assert rig.step(order, after=timedelta(seconds=3)).kind is StepKind.RETRY
    assert [a.kind for a in rig.alerts] == [AlertKind.GATEWAY_HALTED]


def test_a_gateway_halted_resend_closes_the_resend_alerts_and_proves_nothing() -> None:

    rig = Rig(steps=(UNKNOWN_LOST, WriteStep(PlaceOutcome.NOT_SENT, "halted")))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert step.kind is StepKind.RETRY
    assert rig.state(order) == OrderState.UNKNOWN
    assert [a.kind for a in rig.alerts] == [AlertKind.GATEWAY_HALTED]
    assert rig.alerts[0].reason == "halted"
    asked: list[str] = []

    async def count(request: OrderRequest) -> PlaceResult:
        asked.append(request.client_order_id)
        return PlaceResult(PlaceOutcome.UNKNOWN, code="timeout")

    rig.broker.place = count  # type: ignore[method-assign]
    assert rig.step(order, after=timedelta(seconds=2)).kind is StepKind.RETRY
    assert asked == []
    assert len(rig.alerts) == 1


def test_a_not_sent_resend_is_no_evidence() -> None:
    rig = Rig(steps=(UNKNOWN_LOST, NOT_SENT))
    order = rig.send()
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY
    assert rig.state(order) == OrderState.UNKNOWN


def test_the_resend_is_not_closed_by_answers_about_the_resend_itself() -> None:
    for step_script in (HTTP_429, CONNECT_FAILED, DEADLINE):
        rig = Rig(steps=(UNKNOWN_LOST, step_script, UNKNOWN_STORED))
        order = rig.send()
        step = rig.step(order, after=timedelta(seconds=1))
        assert (step.kind, step.delay) == (StepKind.RETRY, timedelta(seconds=1))

        assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY


def test_an_unread_account_ends_the_resends_of_a_purchase() -> None:

    unread = WriteStep(PlaceOutcome.NOT_SENT, "unconfirmed_account")
    rig = Rig(steps=(UNKNOWN_LOST, unread, UNKNOWN_STORED))
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.reason) == (StepKind.RETRY, "no_candidate")
    assert rig.step(order, after=timedelta(seconds=1)).reason == "no_candidate"
    assert rig.broker._place_steps == (UNKNOWN_STORED,)  # pyright: ignore[reportPrivateUsage]


HELD = (Position("SOXL", Decimal(4), PRICE),)


def test_a_sale_is_linked_from_the_list_and_not_sent_again() -> None:

    rig = Rig(steps=(UNKNOWN_STORED, HTTP_409), side=Side.SELL, holdings=HELD)
    order = rig.send()
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)
    assert rig.broker._place_steps == (HTTP_409,)  # pyright: ignore[reportPrivateUsage]


def test_a_sale_waits_for_the_list_before_it_is_sent_again() -> None:
    rig = Rig(side=Side.SELL, holdings=HELD)
    order = rig.send()
    shown = rig.broker.list_orders

    async def fail(_query: OrderQuery) -> tuple[BrokerOrder, ...]:
        raise BrokerError("no answer")

    rig.broker.list_orders = fail  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.reason, step.delay) == (
        StepKind.RETRY,
        "unlisted",
        timedelta(seconds=1),
    )
    assert rig.state(order) is OrderState.UNKNOWN
    rig.broker.list_orders = shown  # type: ignore[method-assign]
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.DONE


def test_two_listed_sales_are_a_case_inside_the_resend_window() -> None:
    rig = Rig(steps=(UNKNOWN_STORED, HTTP_409), side=Side.SELL, holdings=HELD)
    order = rig.send()
    rig.stray(at=T0, side=Side.SELL)
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.reason) == (StepKind.CASE, "several_candidates")
    assert rig.broker._place_steps == (HTTP_409,)  # pyright: ignore[reportPrivateUsage]


def test_a_shadow_reconciler_closes_unknown_as_not_received_without_asking_the_broker() -> None:
    rig = Rig(shadow=True)
    order = rig.send()
    for name in ("place", "list_orders", "positions"):
        setattr(rig.broker, name, _forbidden)
    step = rig.step(order, after=timedelta(minutes=9))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)
    assert (rig.alerts, rig.case_count(order)) == ([], 0)
    events = asyncio.run(rig.ledger.order_events(order))
    assert (events[-1].broker_code, events[-1].cause) == (SHADOW_CODE, EventCause.RECONCILE)


def test_a_resend_the_caller_refuses_goes_straight_to_the_list_match() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), may_resend=lambda _order: False)
    order = rig.send()
    rig.broker.place = _forbidden  # type: ignore[method-assign]
    rig.stray(at=T0 + timedelta(seconds=10))
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)


async def _forbidden(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("the broker must not be asked")


def test_the_resend_carries_the_kept_digest() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send(digest=SHA)
    seen: list[str | None] = []
    original = rig.broker.place

    async def spy(request: OrderRequest):
        seen.append(request.expect_body_sha256)
        return await original(request)

    rig.broker.place = spy  # type: ignore[method-assign]
    rig.step(order, after=timedelta(seconds=1))
    assert seen == [SHA]


def test_a_missing_digest_still_allows_the_resend() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send(digest=None)
    assert rig.step(order, after=timedelta(seconds=1)).state is OrderState.ACCEPTED


def test_a_resend_that_raises_is_retried() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()

    async def boom(_request: OrderRequest):
        raise ConnectionResetError("down")

    rig.broker.place = boom  # type: ignore[method-assign]
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.RETRY


def _after_resend_window() -> timedelta:
    return ReconcileConfig().resend_window + timedelta(seconds=1)


def test_one_candidate_inside_the_window_links_the_order() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(seconds=30))
    step = rig.step(order, after=_after_resend_window())
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)
    held = asyncio.run(rig.ledger.get_order(order))
    assert held.broker_order_id == "X1"


def test_the_window_edges_are_inclusive_and_outside_is_no_candidate() -> None:

    end = ReconcileConfig().resend_window + timedelta(seconds=120)
    for offset, matched in (
        (timedelta(seconds=-5), True),
        (end, True),
        (timedelta(seconds=-6), False),
        (end + timedelta(seconds=1), False),
    ):
        rig = Rig(steps=(UNKNOWN_LOST,), may_resend=lambda _order: False)
        order = rig.send()
        rig.stray(at=T0 + offset)
        step = rig.step(order, after=end + timedelta(seconds=5))
        assert (step.kind is StepKind.DONE) is matched, offset


def test_two_candidates_open_a_case_and_do_not_link() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(seconds=10), broker_order_id="X1")
    rig.stray(at=T0 + timedelta(seconds=20), broker_order_id="X2")
    step = rig.step(order, after=_after_resend_window())
    assert (step.kind, step.reason, step.candidates) == (
        StepKind.CASE,
        "several_candidates",
        ("X1", "X2"),
    )
    assert rig.state(order) == OrderState.UNKNOWN
    assert [a.kind for a in rig.alerts] == [AlertKind.CASE_OPENED]


def test_two_unknown_orders_of_the_same_terms_are_a_case_not_a_link() -> None:
    rig = Rig(steps=(UNKNOWN_LOST, UNKNOWN_LOST))
    order = rig.send()
    other = rig.send("o2")
    assert other != order
    rig.stray(at=T0 + timedelta(seconds=10))
    step = rig.step(order, after=_after_resend_window())
    assert (step.kind, step.reason) == (StepKind.CASE, "indistinguishable_unknown_orders")


def test_a_broker_order_already_linked_is_not_a_candidate() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    first = rig.send("o2")
    assert rig.step(first, after=timedelta(seconds=1)).state is OrderState.ACCEPTED
    rig.broker._place_steps = (UNKNOWN_LOST,)  # pyright: ignore[reportPrivateUsage]
    second = rig.send("o1")
    step = rig.step(second, after=_after_resend_window())
    assert step.kind is StepKind.RETRY
    assert rig.state(second) == OrderState.UNKNOWN


def test_a_candidate_of_other_terms_does_not_match() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(seconds=10), quantity=5)
    assert rig.step(order, after=_after_resend_window()).kind is StepKind.RETRY


def test_no_candidate_before_fifteen_minutes_waits() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    step = rig.step(order, after=timedelta(minutes=14))
    assert step.kind is StepKind.RETRY
    assert rig.state(order) == OrderState.UNKNOWN


def test_no_candidate_after_fifteen_minutes_and_equal_positions_is_not_received() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)
    assert rig.alerts == []


def test_a_position_mismatch_opens_a_case_instead() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.reason) == (StepKind.CASE, "position_mismatch")
    assert rig.state(order) == OrderState.UNKNOWN


def test_an_open_order_of_the_same_side_opens_a_case_instead() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(minutes=10), quantity=7)
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.reason) == (StepKind.CASE, "open_order_same_side")


def test_a_case_is_resolved_when_the_order_is_later_found() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    assert rig.step(order, after=timedelta(minutes=16)).kind is StepKind.CASE
    rig.stray(at=T0 + timedelta(seconds=10))
    assert rig.step(order, after=timedelta(seconds=30)).state is OrderState.ACCEPTED
    (case,) = asyncio.run(rig.cases.cases(order))
    assert case.resolution is CaseResolution.FILL_CONFIRMED


def test_an_unknown_that_stays_unsettled_for_thirty_minutes_becomes_a_case() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(minutes=10), quantity=7)

    async def fail(*_a: object) -> None:
        raise ConnectionResetError

    rig.broker.list_orders = fail  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(minutes=31))
    assert (step.kind, step.reason) == (StepKind.CASE, "timed_out")


def _in_flight_peer(rig: Rig, state: OrderState) -> uuid.UUID:

    async def make() -> uuid.UUID:
        peer = uuid.uuid4()
        await rig.ledger.record_intent(
            NewOrder(
                peer,
                rig.session,
                "peer",
                "SOXL",
                Side.BUY,
                Decimal(4),
                PRICE,
                MarketSession.REGULAR,
                T0,
                book=Book.CORE,
            )
        )
        if state is OrderState.SENDING:
            await rig.ledger.transition(peer, state, cause=EventCause.INTENT, at=T0)
        return peer

    return asyncio.run(make())


def test_a_sending_or_intended_peer_stops_the_automatic_link() -> None:
    for state in (OrderState.SENDING, OrderState.INTENDED):
        rig = Rig(steps=(UNKNOWN_LOST,))
        order = rig.send()
        _in_flight_peer(rig, state)
        rig.stray(at=T0 + timedelta(seconds=10))
        step = rig.step(order, after=_after_resend_window())
        assert (step.kind, step.reason) == (StepKind.RETRY, "peer_unsettled"), state
        assert rig.state(order) == OrderState.UNKNOWN
        late = rig.step(order, after=timedelta(minutes=30))
        assert (late.kind, late.reason) == (StepKind.CASE, "timed_out")


def test_a_peer_blocks_the_link_after_the_second_look_too() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    _in_flight_peer(rig, OrderState.SENDING)
    calls = {"n": 0}
    original = rig.broker.list_orders

    async def second_look_shows_it(query: OrderQuery) -> tuple[BrokerOrder, ...]:
        calls["n"] += 1
        if calls["n"] == 3:
            rig.stray(at=T0 + timedelta(seconds=10))
        return await original(query)

    rig.broker.list_orders = second_look_shows_it  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.reason) == (StepKind.RETRY, "peer_unsettled")


def test_the_second_look_alone_can_find_the_order() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    calls = {"n": 0}
    original = rig.broker.list_orders

    async def appears_late(query: OrderQuery) -> tuple[BrokerOrder, ...]:
        calls["n"] += 1
        if calls["n"] == 3:
            rig.stray(at=T0 + timedelta(seconds=10))
        return await original(query)

    rig.broker.list_orders = appears_late  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)


def test_a_resend_that_comes_back_with_another_digest_halts() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send(digest=SHA)

    async def other_body(_request: OrderRequest) -> PlaceResult:
        return PlaceResult(PlaceOutcome.ACCEPTED, broker_order_id="Z1", sent_body_sha256="ef" * 32)

    rig.broker.place = other_body  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.reason) == (StepKind.HALT, "body_digest_changed")
    assert rig.state(order) == OrderState.UNKNOWN
    assert [a.kind for a in rig.alerts] == [AlertKind.HALT]


def test_an_order_settled_by_someone_else_meanwhile_is_done_without_a_case() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    original = rig.ledger.transition

    async def poller_first(order_id: uuid.UUID, new_state: OrderState, **kwargs: Any) -> None:
        await original(
            order_id, OrderState.ACCEPTED, cause=EventCause.POLL, at=T0, broker_order_id="P1"
        )
        await original(order_id, new_state, **kwargs)

    rig.ledger.transition = poller_first  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)
    assert (rig.alerts, rig.case_count(order)) == ([], 0)


def _settled_first(rig: Rig, cause: EventCause) -> None:

    original = rig.ledger.transition

    async def closed_first(order_id: uuid.UUID, new_state: OrderState, **kwargs: Any) -> None:
        await original(order_id, OrderState.NOT_RECEIVED, cause=cause, at=T0)
        await original(order_id, new_state, **kwargs)

    rig.ledger.transition = closed_first  # type: ignore[method-assign]


def test_a_link_after_an_operators_not_received_is_a_critical_conflict() -> None:

    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    _settled_first(rig, EventCause.OPERATOR)
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)
    assert [(a.kind, a.order_id) for a in rig.alerts] == [(AlertKind.OPERATOR_CONFLICT, order)]
    assert len(rig.alerts[0].candidates) == 1


def test_an_operator_conflict_that_could_not_be_told_is_told_by_a_later_pass() -> None:

    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    _settled_first(rig, EventCause.OPERATOR)
    rig.fail_alerts = True
    assert rig.step(order, after=timedelta(seconds=1)).kind is StepKind.DONE
    tried: list[ReconcileAlert] = []
    original = rig.reconciler._alert  # pyright: ignore[reportPrivateUsage]

    async def count(alert: ReconcileAlert) -> None:
        tried.append(alert)
        await original(alert)

    rig.reconciler._alert = count  # pyright: ignore[reportPrivateUsage]

    def later(seconds: int) -> int:

        rig.clock.advance(timedelta(seconds=seconds))
        assert asyncio.run(rig.reconciler.reconcile_session(rig.session)) == ()
        return len(tried)

    assert later(2) == 0
    assert later(28) == 1
    rig.fail_alerts = False
    assert later(29) == 1
    assert later(1) == 2
    assert [(a.kind, a.order_id) for a in rig.alerts] == [(AlertKind.OPERATOR_CONFLICT, order)]
    assert len(rig.alerts[0].candidates) == 1
    assert later(3600) == 2


def test_a_link_after_another_not_received_stays_silent() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    _settled_first(rig, EventCause.RECOVERY)
    step = rig.step(order, after=timedelta(seconds=1))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)
    assert rig.alerts == []


def test_an_order_without_a_limit_price_is_a_case() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    stop_id = uuid.uuid4()

    async def make() -> None:
        await rig.ledger.record_intent(
            NewOrder(
                stop_id,
                rig.session,
                "stop",
                "SOXL",
                Side.SELL,
                Decimal(1),
                None,
                MarketSession.REGULAR,
                T0,
                stop_price=Decimal("9.00"),
                book=Book.CORE,
            )
        )
        await rig.ledger.transition(stop_id, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
        await rig.ledger.transition(
            stop_id, OrderState.UNKNOWN, cause=EventCause.SEND_RESULT, at=T0, broker_code="timeout"
        )

    asyncio.run(make())
    step = rig.step(stop_id)
    assert (step.kind, step.reason) == (StepKind.CASE, "not_matchable")


def test_a_failing_positions_query_is_retried() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.broker.positions = _forbidden  # type: ignore[method-assign]
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.reason) == (StepKind.RETRY, "position_failed")


def test_an_open_order_of_the_other_side_does_not_block_not_received() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(minutes=10), quantity=7, side=Side.SELL)
    step = rig.step(order, after=timedelta(minutes=16))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)


def test_an_open_order_the_ledger_holds_does_not_block_not_received() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    first = rig.send("o2", quantity=7)
    assert rig.step(first, after=timedelta(seconds=1)).state is OrderState.ACCEPTED
    rig.broker._place_steps = (UNKNOWN_LOST,)  # pyright: ignore[reportPrivateUsage]
    second = rig.send("o1")
    step = rig.step(second, after=timedelta(minutes=16))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.NOT_RECEIVED)


def test_the_resend_window_and_the_confirm_time_are_inclusive_at_their_edges() -> None:
    sent: list[int] = []
    for seconds, resent in ((480, True), (481, False)):
        rig = Rig(steps=(UNKNOWN_LOST,))
        order = rig.send()
        original = rig.broker.place

        async def spy(request: OrderRequest, _original: Callable[..., Any] = original) -> Any:
            sent.append(1)
            return await _original(request)

        rig.broker.place = spy  # type: ignore[method-assign]
        before = len(sent)
        rig.step(order, after=timedelta(seconds=seconds))
        assert (len(sent) > before) is resent, seconds
    for seconds, settled in ((899, False), (900, True)):
        rig = Rig(steps=(UNKNOWN_LOST,))
        order = rig.send()
        rig.reconciler._resend_closed.add(order)  # pyright: ignore[reportPrivateUsage]
        step = rig.step(order, after=timedelta(seconds=seconds))
        assert (step.kind is StepKind.DONE) is settled, seconds


def test_a_resend_that_created_the_order_late_widens_the_match_window() -> None:
    rig = Rig(steps=(UNKNOWN_LOST, UNKNOWN_STORED))
    order = rig.send()
    first = rig.step(order, after=timedelta(minutes=7))
    assert first.kind is StepKind.RETRY
    step = rig.step(order, after=timedelta(minutes=2))
    assert (step.kind, step.state) == (StepKind.DONE, OrderState.ACCEPTED)


def test_an_alert_that_fails_is_tried_again_and_does_not_fail_the_decision() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    rig.fail_alerts = True
    first = rig.step(order, after=timedelta(minutes=16))
    assert (first.kind, first.reason) == (StepKind.CASE, "position_mismatch")
    assert rig.alerts == []
    rig.fail_alerts = False
    rig.step(order, after=timedelta(seconds=1))
    assert [a.kind for a in rig.alerts] == [AlertKind.CASE_OPENED]


def test_an_open_case_is_alerted_again_every_thirty_minutes() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    rig.step(order, after=timedelta(minutes=16))
    assert len(rig.alerts) == 1
    rig.step(order, after=timedelta(minutes=29))
    assert len(rig.alerts) == 1
    rig.step(order, after=timedelta(minutes=1))
    assert len(rig.alerts) == 2
    (case,) = asyncio.run(rig.cases.cases(order))
    assert len(case.attempts) == 1


def test_a_restarted_reconciler_alerts_again_on_its_first_decision() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    rig.step(order, after=timedelta(minutes=16))
    fresh = Reconciler(
        rig.ledger,
        rig.broker,
        rig.cases,
        rig.clock,
        rig._alert,  # pyright: ignore[reportPrivateUsage]
        may_resend=lambda _order: True,
    )
    asyncio.run(fresh.reconcile_order(order))
    assert len(rig.alerts) == 2


def test_a_restarted_reconciler_widens_the_window_to_the_end_of_the_resend_window() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), may_resend=lambda _order: False)
    order = rig.send()

    rig.stray(at=T0 + timedelta(minutes=5), broker_order_id="X1")
    rig.stray(at=T0 + timedelta(minutes=6), broker_order_id="X2")
    fresh = Reconciler(
        rig.ledger,
        rig.broker,
        rig.cases,
        rig.clock,
        rig._alert,  # pyright: ignore[reportPrivateUsage]
        may_resend=lambda _order: False,
    )
    rig.clock.advance(timedelta(minutes=9))
    step = asyncio.run(fresh.reconcile_order(order))
    assert (step.kind, step.reason, step.candidates) == (
        StepKind.CASE,
        "several_candidates",
        ("X1", "X2"),
    )


def test_a_link_that_hits_a_taken_broker_order_id_is_a_case_not_a_halt() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,))
    order = rig.send()
    rig.stray(at=T0 + timedelta(seconds=10))
    original = rig.ledger.transition

    async def taken(order_id: uuid.UUID, new_state: OrderState, **kwargs: Any) -> None:
        if new_state is OrderState.ACCEPTED:
            raise BrokerOrderIdTakenError("held by another live order")
        await original(order_id, new_state, **kwargs)

    rig.ledger.transition = taken  # type: ignore[method-assign]
    step = rig.step(order, after=_after_resend_window())
    assert (step.kind, step.reason, step.candidates) == (
        StepKind.CASE,
        "broker_order_id_taken",
        ("X1",),
    )
    assert [a.kind for a in rig.alerts] == [AlertKind.CASE_OPENED]
    assert rig.state(order) == OrderState.UNKNOWN


def test_the_shadow_mode_comes_from_the_broker_type() -> None:
    real = Rig(steps=(UNKNOWN_LOST,))
    order = real.send()
    step = real.step(order, after=timedelta(minutes=16))
    assert step.state is OrderState.NOT_RECEIVED
    events = asyncio.run(real.ledger.order_events(order))
    assert events[-1].broker_code == "reconcile_no_candidate"
    shadow = Rig(shadow=True)
    shadow_order = shadow.send()
    shadow_events = asyncio.run(shadow.ledger.order_events(shadow_order))
    shadow.step(shadow_order)
    assert asyncio.run(shadow.ledger.order_events(shadow_order))[-1].broker_code == SHADOW_CODE
    assert len(shadow_events) < len(asyncio.run(shadow.ledger.order_events(shadow_order)))


def test_a_changed_decision_adds_an_attempt_to_the_same_case() -> None:
    rig = Rig(steps=(UNKNOWN_LOST,), holdings=(Position("SOXL", Decimal(4), PRICE),))
    order = rig.send()
    rig.step(order, after=timedelta(minutes=16))
    rig.stray(at=T0 + timedelta(minutes=10), quantity=7)
    rig.step(order, after=timedelta(seconds=1))
    (case,) = asyncio.run(rig.cases.cases(order))
    reasons = [a["reason"] for a in case.attempts if isinstance(a, dict)]
    assert reasons == ["position_mismatch", "open_order_same_side"]


def test_a_cancel_order_in_unknown_opens_one_case_and_one_alert() -> None:
    rig = Rig()
    target = rig.send()
    cancel = asyncio.run(_unknown_cancel(rig, target))
    assert rig.step(cancel).kind is StepKind.DEFERRED
    rig.step(cancel, after=timedelta(seconds=1))
    assert (rig.case_count(cancel), len(rig.alerts)) == (1, 1)


def test_one_failing_order_does_not_stop_the_others() -> None:
    rig = Rig(steps=(UNKNOWN_STORED, UNKNOWN_STORED))
    bad = rig.send("o1")
    good = rig.send("o2", quantity=5)
    rig.clock.advance(timedelta(seconds=1))
    original = rig.reconciler.reconcile_order

    async def fails_for_bad(order_id: uuid.UUID) -> Step:
        if order_id == bad:
            raise ConnectionResetError("ledger down")
        return await original(order_id)

    rig.reconciler.reconcile_order = fails_for_bad  # type: ignore[method-assign]
    done = dict(asyncio.run(rig.reconciler.reconcile_session(rig.session)))
    assert (done[bad].kind, done[good].kind) == (StepKind.RETRY, StepKind.DONE)


async def _unknown_cancel(rig: Rig, target: uuid.UUID) -> uuid.UUID:
    cancel = uuid.uuid4()
    await rig.ledger.record_intent(
        NewOrder(
            cancel,
            rig.session,
            "c-review",
            "SOXL",
            Side.BUY,
            None,
            None,
            MarketSession.REGULAR,
            T0,
            kind=OrderKind.CANCEL,
            target_order_id=target,
            book=Book.CORE,
        )
    )
    await rig.ledger.transition(cancel, OrderState.SENDING, cause=EventCause.INTENT, at=T0)
    await rig.ledger.transition(
        cancel, OrderState.UNKNOWN, cause=EventCause.SEND_RESULT, at=T0, broker_code="timeout"
    )
    return cancel


def test_an_order_that_is_not_unknown_is_done() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    rig.step(order, after=timedelta(seconds=1))
    assert rig.step(order).kind is StepKind.DONE


def test_reconcile_session_decides_each_unknown_order() -> None:
    rig = Rig(steps=(UNKNOWN_STORED,))
    order = rig.send()
    rig.clock.advance(timedelta(seconds=1))
    done = asyncio.run(rig.reconciler.reconcile_session(rig.session))
    assert [(o, s.kind) for o, s in done] == [(order, StepKind.DONE)]


def test_run_order_waits_with_the_given_sleep_until_settled() -> None:
    rig = Rig(steps=(UNKNOWN_STORED, HTTP_409, HTTP_409))
    order = rig.send()
    rig.clock.advance(timedelta(seconds=1))
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        rig.clock.advance(timedelta(seconds=seconds))

    step = asyncio.run(rig.reconciler.run_order(order, sleep))
    assert (step.kind, slept) == (StepKind.DONE, [1.0, 1.0])
