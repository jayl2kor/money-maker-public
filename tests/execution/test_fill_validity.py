import asyncio
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.clock import ManualClock
from money_maker.core.errors import InvalidValueError
from money_maker.execution.broker import BrokerOrderStatus, OrderRequest, PlaceOutcome
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import BarResult, FillConfig, FillOrder, FillStatus
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.paper_broker import PaperBroker
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.rules import OutcomeReason

D = Decimal
DAY = date(2026, 12, 3)
MINUTE = timedelta(minutes=1)
DAY_S, PRE, REG, AFTER = (
    MarketSession.DAY,
    MarketSession.PRE,
    MarketSession.REGULAR,
    MarketSession.AFTER,
)
PREMARKET_OPEN = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
OPENING = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
CLOSING = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
POLICIES = (
    BookPolicy(Book.CORE, CapMode.REJECT, D("0.01")),
    BookPolicy(Book.SWING, CapMode.CLIP, D("0.01")),
)
RATES = CostRates(fee_bps=D(10), slippage_bps=D(0), spread_bps=D(20))
FILLED, DROPPED = FillStatus.FILLED, FillStatus.DROPPED


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


MODEL = BarFillModel(FillConfig(costs=CostProfile.uniform(RATES)), Weekdays())


def bar_frame(start: datetime, session: MarketSession) -> BarFrame:
    p = D(10)
    bar = Bar("SOXL", start, start + MINUTE, DAY, session, p, p, p, p, D(1000), 1)
    return BarFrame(start, start + MINUTE, DAY, session, (bar,))


def books() -> FillBooks:
    rich = PaperAccount(cash=D(100_000), holdings=(Holding("SOXL", D(100), D(1000)),))
    return FillBooks(BookState(rich), BookState(rich))


def buy(oid: str, book: Book, window: MarketSession, limit: str = "11") -> FillOrder:
    return FillOrder(oid, "SOXL", Side.BUY, 1, D(limit), book=book, session_window=window)


def judged(
    orders: tuple[FillOrder, ...], frame: BarFrame, prev: datetime | None
) -> dict[str, tuple[FillStatus, OutcomeReason | None]]:
    result = MODEL.process_bar(books(), POLICIES, orders, frame, prev_bar_end=prev)
    return {o.order_id: (o.status, o.reason) for o in result.outcomes}


def cash(result: BarResult, book: Book) -> Decimal:
    return result.books.state(book).account.cash


@pytest.mark.parametrize(
    ("boundary", "before"),
    [(PREMARKET_OPEN, DAY_S), (OPENING, PRE), (CLOSING, REG)],
    ids=["overnight", "premarket", "regular"],
)
def test_a_swing_order_lives_through_the_last_bar_of_its_phase(
    boundary: datetime, before: MarketSession
) -> None:

    last = bar_frame(boundary - MINUTE, before)
    result = MODEL.process_bar(
        books(), POLICIES, (buy("o", Book.SWING, before),), last, prev_bar_end=boundary - MINUTE
    )
    assert [(o.order_id, o.status, o.reason) for o in result.outcomes] == [("o", FILLED, None)]
    fill = result.outcomes[0].fill
    assert fill is not None
    assert (fill.filled_at, str(fill.price)) == (boundary, "10.010")
    paper = PaperBroker(MODEL, ManualClock(boundary - MINUTE), books(), judgment_bars=1)
    oid = place(paper, "5", before)
    paper.on_bar(last, books(), POLICIES)
    assert state(paper, oid) == (BrokerOrderStatus.CANCELED, "expired", D(0))


@pytest.mark.parametrize(
    ("boundary", "before", "after"),
    [(PREMARKET_OPEN, DAY_S, PRE), (OPENING, PRE, REG), (CLOSING, REG, AFTER)],
    ids=["overnight", "premarket", "regular"],
)
def test_an_order_of_the_phases_last_bar_expires_on_the_next_phase(
    boundary: datetime, before: MarketSession, after: MarketSession
) -> None:

    following = bar_frame(boundary, after)
    old, new = buy("old", Book.SWING, before), buy("new", Book.SWING, after)
    result = MODEL.process_bar(books(), POLICIES, (old, new), following, prev_bar_end=boundary)
    got = {o.order_id: (o.status, o.reason, o.fill is None) for o in result.outcomes}
    assert got == {"old": (DROPPED, OutcomeReason.EXPIRED, True), "new": (FILLED, None, False)}
    assert cash(result, Book.SWING) == D(100_000) - D("10.01") * D("1.001")


def test_a_core_order_lives_in_the_regular_session_only() -> None:

    order = (buy("core", Book.CORE, REG),)
    assert judged(order, bar_frame(OPENING - MINUTE, PRE), OPENING - MINUTE) == {
        "core": (DROPPED, OutcomeReason.EXPIRED)
    }
    assert judged(order, bar_frame(OPENING, REG), OPENING) == {"core": (FILLED, None)}
    assert judged(order, bar_frame(CLOSING - MINUTE, REG), CLOSING - MINUTE) == {
        "core": (FILLED, None)
    }
    assert judged(order, bar_frame(CLOSING, AFTER), CLOSING) == {
        "core": (DROPPED, OutcomeReason.EXPIRED)
    }


@pytest.mark.parametrize(
    ("start", "session", "reason"),
    [
        (CLOSING + 2 * MINUTE, AFTER, OutcomeReason.GAP),
        (CLOSING + MINUTE, REG, OutcomeReason.EXPIRED),
    ],
    ids=["time_gap", "session_gap"],
)
def test_an_entry_expires_at_a_time_or_session_gap(
    start: datetime, session: MarketSession, reason: OutcomeReason
) -> None:

    entry = (buy("entry", Book.SWING, AFTER),)
    result = MODEL.process_bar(
        books(), POLICIES, entry, bar_frame(start, session), prev_bar_end=CLOSING + MINUTE
    )
    assert [(o.order_id, o.status, o.reason, o.fill) for o in result.outcomes] == [
        ("entry", DROPPED, reason, None)
    ]
    assert cash(result, Book.SWING) == D(100_000)


def test_a_gap_wins_over_a_session_change() -> None:

    orders = (buy("pre", Book.SWING, PRE), buy("core", Book.CORE, REG))
    got = judged(orders, bar_frame(OPENING + MINUTE, REG), OPENING - MINUTE)
    assert got == {"pre": (DROPPED, OutcomeReason.GAP), "core": (DROPPED, OutcomeReason.GAP)}


def test_the_gap_compares_instants() -> None:

    order = (buy("core", Book.CORE, REG),)
    seoul = OPENING.astimezone(timezone(timedelta(hours=9)))
    assert judged(order, bar_frame(OPENING, REG), seoul) == {"core": (FILLED, None)}
    assert judged(order, bar_frame(OPENING, REG), OPENING + MINUTE) == {
        "core": (DROPPED, OutcomeReason.GAP)
    }
    with pytest.raises(InvalidValueError, match="naive"):
        judged(order, bar_frame(OPENING, REG), OPENING.replace(tzinfo=None))


@pytest.mark.parametrize("book", list(Book))
@pytest.mark.parametrize("bar_session", list(MarketSession))
@pytest.mark.parametrize("window", list(MarketSession))
def test_an_order_is_judged_only_on_its_own_session(
    book: Book, bar_session: MarketSession, window: MarketSession
) -> None:

    got = judged((buy("o", book, window),), bar_frame(OPENING, bar_session), OPENING)
    assert got == {
        "o": (FILLED, None) if window is bar_session else (DROPPED, OutcomeReason.EXPIRED)
    }


def broker(life: int) -> PaperBroker:
    return PaperBroker(MODEL, ManualClock(OPENING), books(), judgment_bars=life)


def place(paper: PaperBroker, limit: str, window: MarketSession = REG) -> str:
    request = OrderRequest(
        "c1", "SOXL", Side.BUY, 1, D(limit), book=Book.SWING, session_window=window
    )
    result = asyncio.run(paper.place(request))
    assert result.outcome is PlaceOutcome.ACCEPTED
    assert result.broker_order_id is not None
    return result.broker_order_id


def state(paper: PaperBroker, oid: str) -> tuple[str, str | None, Decimal]:
    order = asyncio.run(paper.get_order(oid))
    return order.status, order.close_reason, order.execution.filled_quantity


def drive(paper: PaperBroker, *bars: tuple[int, MarketSession]) -> None:
    for minute, session in bars:
        paper.on_bar(bar_frame(OPENING + minute * MINUTE, session), books(), POLICIES)


def test_an_unfilled_order_expires_exactly_at_the_end_of_its_life() -> None:
    paper = broker(3)
    oid = place(paper, "5")
    drive(paper, (0, REG), (1, REG))
    assert state(paper, oid) == (BrokerOrderStatus.PENDING, None, D(0))
    drive(paper, (2, REG))
    assert state(paper, oid) == (BrokerOrderStatus.CANCELED, "expired", D(0))


def test_a_fill_on_the_last_bar_of_the_life_is_a_fill() -> None:
    paper = broker(2)
    oid = place(paper, "5")
    drive(paper, (0, REG))
    assert state(paper, oid)[0] == BrokerOrderStatus.PENDING
    paper.on_bar(
        BarFrame(
            OPENING + MINUTE,
            OPENING + 2 * MINUTE,
            DAY,
            REG,
            (
                Bar(
                    "SOXL",
                    OPENING + MINUTE,
                    OPENING + 2 * MINUTE,
                    DAY,
                    REG,
                    D(4),
                    D(4),
                    D(4),
                    D(4),
                    D(1000),
                    1,
                ),
            ),
        ),
        books(),
        POLICIES,
    )
    assert state(paper, oid) == (BrokerOrderStatus.FILLED, None, D(1))


@pytest.mark.parametrize(
    ("second", "reason"),
    [((1, AFTER), "expired"), ((2, REG), "gap")],
    ids=["window", "gap"],
)
def test_a_window_change_or_a_gap_ends_the_life_early(
    second: tuple[int, MarketSession], reason: str
) -> None:
    paper = broker(3)
    oid = place(paper, "5")
    drive(paper, (0, REG), second)
    assert state(paper, oid) == (BrokerOrderStatus.CANCELED, reason, D(0))
