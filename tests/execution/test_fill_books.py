from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.errors import InvalidValueError
from money_maker.execution.fill_judge import BookJudge
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import (
    BarResult,
    FillConfig,
    FillOrder,
    FillStatus,
    Settlement,
)
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.rules import OutcomeReason
from money_maker.matching.unsettled import UnsettledLot

D = Decimal
DAY = date(2026, 12, 3)
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
REG, PRE, AFTER = MarketSession.REGULAR, MarketSession.PRE, MarketSession.AFTER
CORE = BookPolicy(Book.CORE, CapMode.REJECT, D("0.01"))
SWING = BookPolicy(Book.SWING, CapMode.CLIP, D("0.01"))
V104 = (CORE, SWING)
RATES = CostRates(fee_bps=D(10), slippage_bps=D(0), spread_bps=D(20))
UNIT = D("10.01") * D("1.001")


class Weekdays:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


def frame(session: MarketSession = REG, day: date = DAY, volume: str = "1000") -> BarFrame:
    start = T0 + (day - DAY)
    bar = Bar("SOXL", start, start + MINUTE, day, session, D(10), D(10), D(10), D(10), D(volume), 7)
    return BarFrame(start, start + MINUTE, day, session, (bar,))


def order(
    oid: str, book: Book, side: Side, qty: int, limit: str = "", **extra: object
) -> FillOrder:
    price = D(limit) if limit else (D(11) if side is Side.BUY else D(9))
    window = extra.pop("window", REG)
    return FillOrder(oid, "SOXL", side, qty, price, book=book, session_window=window, **extra)  # pyright: ignore[reportArgumentType]


def books(core: PaperAccount | None = None, swing: PaperAccount | None = None) -> FillBooks:
    rich = PaperAccount(cash=D(100_000), holdings=(Holding("SOXL", D(100), D(1000)),))
    return FillBooks(BookState(core or rich), BookState(swing or rich))


def run(
    orders: list[FillOrder],
    start: FillBooks | None = None,
    fr: BarFrame | None = None,
    policies: tuple[BookPolicy, ...] = V104,
) -> BarResult:
    model = BarFillModel(FillConfig(costs=CostProfile.uniform(RATES)), Weekdays())
    return model.process_bar(
        start or books(), policies, tuple(orders), fr or frame(), prev_bar_end=None
    )


def got(result: BarResult) -> dict[str, tuple[FillStatus, OutcomeReason | None, int | None]]:
    return {
        o.order_id: (o.status, o.reason, o.fill.quantity if o.fill else None)
        for o in result.outcomes
    }


FILLED, REJECTED, DROPPED = FillStatus.FILLED, FillStatus.REJECTED, FillStatus.DROPPED


def test_swing_capacity_is_cap_minus_core_fills_and_rejected_core_orders_use_none() -> None:

    result = run(
        [
            order("c1", Book.CORE, Side.BUY, 6),
            order("c2", Book.CORE, Side.BUY, 5),
            order("w1", Book.SWING, Side.BUY, 10),
        ]
    )
    assert got(result) == {
        "c1": (FILLED, None, 6),
        "c2": (REJECTED, OutcomeReason.PARTICIPATION, None),
        "w1": (FILLED, OutcomeReason.CLIPPED, 4),
    }


def test_core_reject_boundary_equal_passes_above_rejects_whole() -> None:
    assert got(run([order("c1", Book.CORE, Side.BUY, 10)]))["c1"] == (FILLED, None, 10)
    assert got(run([order("c1", Book.CORE, Side.BUY, 4), order("c2", Book.CORE, Side.BUY, 6)]))[
        "c2"
    ] == (FILLED, None, 6)
    assert got(run([order("c1", Book.CORE, Side.BUY, 11)]))["c1"] == (
        REJECTED,
        OutcomeReason.PARTICIPATION,
        None,
    )


def test_book_processing_order_comes_from_the_policies() -> None:

    orders = [order("c1", Book.CORE, Side.BUY, 10), order("w1", Book.SWING, Side.BUY, 10)]
    result = run(orders, policies=(SWING, CORE))
    assert got(result) == {"w1": (FILLED, None, 10), "c1": (FILLED, None, 10)}
    assert [o.book for o in result.outcomes] == [Book.SWING, Book.CORE]


def test_swing_clip_by_settled_cash_floors_to_whole_shares() -> None:

    exact = books(swing=PaperAccount(cash=UNIT * 5))
    assert got(run([order("w1", Book.SWING, Side.BUY, 9)], exact))["w1"][2] == 5
    short = books(swing=PaperAccount(cash=UNIT * 5 - D("0.00001")))
    assert got(run([order("w1", Book.SWING, Side.BUY, 9)], short))["w1"] == (
        FILLED,
        OutcomeReason.CLIPPED,
        4,
    )


def test_swing_clip_deducts_capacity_and_cash_in_submission_order() -> None:
    start = books(swing=PaperAccount(cash=UNIT * 5))
    result = run(
        [order("w1", Book.SWING, Side.BUY, 3), order("w2", Book.SWING, Side.BUY, 3)], start
    )
    assert got(result) == {"w1": (FILLED, None, 3), "w2": (FILLED, OutcomeReason.CLIPPED, 2)}


def test_swing_sell_clip_by_holding_and_capacity() -> None:
    held = books(swing=PaperAccount(cash=D(0), holdings=(Holding("SOXL", D(3), D(30)),)))
    assert got(run([order("w1", Book.SWING, Side.SELL, 5)], held))["w1"][2] == 3
    assert got(run([order("w1", Book.SWING, Side.SELL, 50)]))["w1"][2] == 10


def test_clip_to_zero_fills_nothing() -> None:
    result = run([order("w1", Book.SWING, Side.BUY, 5)], books(swing=PaperAccount(cash=D(10))))
    assert got(result) == {"w1": (DROPPED, OutcomeReason.CLIPPED, None)}
    assert result.books.state(Book.SWING).account.cash == D(10)


def test_unreached_swing_order_uses_no_capacity_or_cash() -> None:

    start = books(swing=PaperAccount(cash=UNIT * 8))
    orders = [order("w1", Book.SWING, Side.BUY, 8, "9"), order("w2", Book.SWING, Side.BUY, 8)]
    assert got(run(orders, start)) == {
        "w1": (FillStatus.UNFILLED, OutcomeReason.NOT_TOUCHED, None),
        "w2": (FILLED, None, 8),
    }


def test_second_same_symbol_sell_is_rejected_whole() -> None:

    held = books(swing=PaperAccount(cash=D(0), holdings=(Holding("SOXL", D(5), D(50)),)))
    result = run(
        [order("w1", Book.SWING, Side.SELL, 4), order("w2", Book.SWING, Side.SELL, 4)], held
    )
    assert got(result) == {
        "w1": (FILLED, None, 4),
        "w2": (REJECTED, OutcomeReason.INSUFFICIENT_HOLDING, None),
    }


def test_clipped_swing_buy_below_its_minimum_notional_is_rejected() -> None:

    start = books(swing=PaperAccount(cash=UNIT * D("1.5")))
    swing = order("w1", Book.SWING, Side.BUY, 3, min_notional=D(20))
    result = run([order("c1", Book.CORE, Side.BUY, 1), swing], start)
    assert got(result) == {
        "c1": (FILLED, None, 1),
        "w1": (REJECTED, OutcomeReason.MIN_NOTIONAL, None),
    }
    unclipped = run([order("w1", Book.SWING, Side.BUY, 2, min_notional=D(20))])
    assert got(unclipped)["w1"] == (FILLED, None, 2)


def test_fee_string_form_matches_the_expected() -> None:

    fill = run([order("c1", Book.CORE, Side.BUY, 4)]).outcomes[0].fill
    assert fill is not None
    assert str(fill.fee) == str(D("10.010") * D(4) * (D(10) / 10000)) == "0.040040"


def test_funding_caps_a_buy_at_sum_of_min_quantity_and_cash_over_unit() -> None:

    funding = (FundingLot(D(3), D(1000)), FundingLot(D(5), D(20)))
    result = run(
        [
            order("w1", Book.SWING, Side.BUY, 9, funding=funding),
            order("w2", Book.SWING, Side.BUY, 5),
        ]
    )
    assert got(result) == {"w1": (FILLED, OutcomeReason.CLIPPED, 4), "w2": (FILLED, None, 5)}


def test_funding_without_capacity_fills_nothing_and_is_buy_only() -> None:
    result = run([order("w1", Book.SWING, Side.BUY, 9, funding=())])
    assert got(result) == {"w1": (DROPPED, OutcomeReason.CLIPPED, None)}
    with pytest.raises(InvalidValueError):
        order("w1", Book.SWING, Side.SELL, 1, funding=(FundingLot(D(1), D(1)),))


def test_reject_book_order_with_funding_is_rejected_invalid_book() -> None:

    funded = order("c1", Book.CORE, Side.BUY, 1, funding=(FundingLot(D(1), D(100)),))
    result = run([funded, order("c2", Book.CORE, Side.BUY, 1)])
    assert got(result) == {
        "c1": (REJECTED, OutcomeReason.INVALID_BOOK, None),
        "c2": (FILLED, None, 1),
    }


def test_books_are_isolated() -> None:
    poor = PaperAccount(cash=D(50), holdings=(Holding("SOXL", D(2), D(20)),))
    result = run(
        [order("c1", Book.CORE, Side.SELL, 5), order("c2", Book.CORE, Side.BUY, 5)],
        books(core=poor),
    )
    assert got(result) == {
        "c2": (REJECTED, OutcomeReason.INSUFFICIENT_CASH, None),
        "c1": (REJECTED, OutcomeReason.INSUFFICIENT_HOLDING, None),
    }
    assert result.books.state(Book.SWING).account.holdings == books().swing.account.holdings


def test_reuse_flag_is_per_book_and_per_snapshot_with_lot_order() -> None:

    lots = (
        UnsettledLot("a", date(2026, 12, 7), D(30)),
        UnsettledLot("b", date(2026, 12, 4), D(50)),
    )
    start = FillBooks(
        BookState(PaperAccount(cash=D(10), unsettled=lots), reinvest_unsettled=True),
        BookState(PaperAccount(cash=D(0), unsettled=lots)),
    )
    first = run([order("c1", Book.CORE, Side.BUY, 4), order("w1", Book.SWING, Side.BUY, 4)], start)
    assert got(first)["c1"] == (FILLED, None, 4)
    assert got(first)["w1"] == (DROPPED, OutcomeReason.CLIPPED, None)
    spent = UNIT * 4 - 10 - 30
    core = first.books.state(Book.CORE).account
    assert (core.cash, core.unsettled) == (0, (UnsettledLot("b", date(2026, 12, 4), 50 - spent),))
    off = first.books.with_reinvest(Book.CORE, flag=False)
    assert got(run([order("c2", Book.CORE, Side.BUY, 1)], off))["c2"][1] is (
        OutcomeReason.INSUFFICIENT_CASH
    )


def test_settlement_waits_for_the_first_regular_bar_of_the_day() -> None:

    lot = UnsettledLot("f-1", date(2026, 12, 4), D(100))
    start = FillBooks(
        BookState(PaperAccount(cash=D(0), unsettled=(lot,))),
        BookState(PaperAccount(cash=D(0), unsettled=(lot,))),
    )
    pre = run(
        [order("c1", Book.CORE, Side.BUY, 1, window=PRE)], start, frame(PRE, date(2026, 12, 4))
    )
    assert got(pre)["c1"][1] is OutcomeReason.INSUFFICIENT_CASH
    assert pre.settlements == ()
    regular = run([order("c1", Book.CORE, Side.BUY, 1)], start, frame(REG, date(2026, 12, 4)))
    assert got(regular)["c1"] == (FILLED, None, 1)
    assert regular.settlements == (
        Settlement(Book.CORE, "f-1", D(100)),
        Settlement(Book.SWING, "f-1", D(100)),
    )
    assert regular.books.state(Book.SWING).account.cash == D(100)


def test_session_window_mismatch_expires_without_judgement() -> None:

    after = run([order("c1", Book.CORE, Side.BUY, 1)], fr=frame(AFTER))
    assert got(after) == {"c1": (DROPPED, OutcomeReason.EXPIRED, None)}
    boundary = run([order("w1", Book.SWING, Side.BUY, 1, window=PRE)])
    assert got(boundary) == {"w1": (DROPPED, OutcomeReason.EXPIRED, None)}


def test_fill_carries_book_tag_ladder_and_times() -> None:
    result = run([order("w1", Book.SWING, Side.BUY, 1, tag="dip", level=2, levels=3, intent_seq=7)])
    fill = result.outcomes[0].fill
    assert fill is not None
    assert (fill.book, fill.tag, fill.level, fill.levels) == (Book.SWING, "dip", 2, 3)
    assert (fill.window_start, fill.filled_at) == (T0, T0 + MINUTE)


def test_order_of_a_book_without_policy_is_rejected_invalid_book() -> None:
    result = run(
        [order("w1", Book.SWING, Side.BUY, 1), order("c1", Book.CORE, Side.BUY, 1)],
        policies=(CORE,),
    )
    assert got(result) == {
        "w1": (REJECTED, OutcomeReason.INVALID_BOOK, None),
        "c1": (FILLED, None, 1),
    }


def test_clip_book_judges_on_settled_cash_even_with_the_reuse_flag_on() -> None:

    lots = (UnsettledLot("a", date(2026, 12, 7), D(1000)),)
    state = BookState(PaperAccount(cash=D(5), unsettled=lots), reinvest_unsettled=True)
    judge = BookJudge(
        FillConfig(costs=CostProfile.uniform(RATES)), Weekdays(), SWING, frame(), RATES
    )
    result = judge.judge(state, (order("w1", Book.SWING, Side.BUY, 1),))
    assert result.outcomes[0].reason is OutcomeReason.INSUFFICIENT_CASH
    flagged = FillBooks(books().core, state)
    unflagged = FillBooks(books().core, BookState(state.account))
    w1 = order("w1", Book.SWING, Side.BUY, 1)
    assert run([w1], flagged).outcomes == run([w1], unflagged).outcomes


def test_decisions_on_a_transfer_minute_read_cash_after_the_transfer() -> None:

    lot = UnsettledLot("f-1", date(2026, 12, 4), D(100))
    start = FillBooks(BookState(PaperAccount(cash=D(900), unsettled=(lot,))))
    closing = run([], start, frame(REG, date(2026, 12, 4))).books
    decided = closing.transfer(Book.CORE, Book.SWING, D(100))
    assert decided.state(Book.CORE).account.cash == D(900)
    assert decided.state(Book.SWING).account.cash == D(100)
