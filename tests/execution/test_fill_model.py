from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.calendar import SessionBounds
from money_maker.core.errors import InvalidValueError
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import BarResult, FillConfig, FillOrder, FillStatus
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.rules import OutcomeReason

T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
DAY = date(2026, 12, 3)
MINUTE = timedelta(minutes=1)
D = Decimal

REGULAR = CostRates(fee_bps=D(10), slippage_bps=D(5), spread_bps=D(10))
EXTENDED = CostRates(fee_bps=D(20), slippage_bps=D(15), spread_bps=D(30))
PROFILE = CostProfile(regular=REGULAR, extended=EXTENDED)
NO_CAP = (BookPolicy(Book.CORE, CapMode.REJECT, None), BookPolicy(Book.SWING, CapMode.CLIP, None))


class WeekdayCalendar:
    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5

    def session_bounds(self, day: date) -> SessionBounds:
        raise NotImplementedError


def bar(
    symbol: str = "SOXL",
    *,
    open_: str = "10",
    high: str | None = None,
    low: str | None = None,
    close: str | None = None,
    volume: str = "1000",
    start: datetime = T0,
    session: MarketSession = MarketSession.REGULAR,
    trading_day: date = DAY,
    seq: int = 1,
) -> Bar:
    o = D(open_)
    c = D(close) if close is not None else o
    return Bar(
        symbol=symbol,
        bar_start=start,
        bar_end=start + MINUTE,
        trading_day=trading_day,
        session=session,
        open=o,
        high=D(high) if high is not None else max(o, c),
        low=D(low) if low is not None else min(o, c),
        close=c,
        volume=D(volume),
        ingest_seq=seq,
    )


def frame(
    *bars: Bar,
    start: datetime = T0,
    session: MarketSession = MarketSession.REGULAR,
    trading_day: date = DAY,
) -> BarFrame:
    return BarFrame(
        bar_start=start,
        bar_end=start + MINUTE,
        trading_day=trading_day,
        session=session,
        bars=bars,
    )


REG = MarketSession.REGULAR


def buy(
    qty: int, limit: str, symbol: str = "SOXL", oid: str = "b1", window: MarketSession = REG
) -> FillOrder:
    return FillOrder(oid, symbol, Side.BUY, qty, D(limit), book=Book.CORE, session_window=window)


def sell(qty: int, limit: str, symbol: str = "SOXL", oid: str = "s1") -> FillOrder:
    return FillOrder(oid, symbol, Side.SELL, qty, D(limit), book=Book.CORE, session_window=REG)


def stop(qty: int, stop_price: str, symbol: str = "SOXL", oid: str = "x1") -> FillOrder:
    return FillOrder(
        oid, symbol, Side.SELL, qty, stop_price=D(stop_price), book=Book.CORE, session_window=REG
    )


def model(**config: object) -> BarFillModel:
    return BarFillModel(
        config=FillConfig(costs=PROFILE, **config),  # pyright: ignore[reportArgumentType]
        calendar=WeekdayCalendar(),
    )


def account(cash: str = "10000", **holdings: tuple[str, str]) -> PaperAccount:
    return PaperAccount(
        cash=D(cash),
        holdings=tuple(Holding(s, D(q), D(c)) for s, (q, c) in sorted(holdings.items())),
    )


def run(
    orders: list[FillOrder],
    fr: BarFrame,
    acct: PaperAccount | None = None,
    prev: datetime | None = None,
    *,
    reinvest: bool = False,
    **config: object,
) -> BarResult:
    core = acct if acct is not None else account(SOXL=("100", "900"))
    return model(**config).process_bar(
        FillBooks(core=BookState(core, reinvest_unsettled=reinvest)),
        NO_CAP,
        tuple(orders),
        fr,
        prev_bar_end=prev,
    )


def core_of(result: BarResult) -> PaperAccount:
    return result.books.state(Book.CORE).account


def outcome_map(result: BarResult) -> dict[str, tuple[FillStatus, OutcomeReason | None]]:
    return {o.order_id: (o.status, o.reason) for o in result.outcomes}


def price_of(result: BarResult, oid: str) -> Decimal | None:
    for o in result.outcomes:
        if o.order_id == oid:
            return o.fill.price if o.fill is not None else None
    raise AssertionError(oid)


def test_gap_drops_every_pending_order_including_stops() -> None:

    orders = [buy(1, "11"), sell(1, "9"), stop(10, "9.5")]
    result = run(orders, frame(bar(open_="10", low="9.4")), prev=T0 - MINUTE)
    assert outcome_map(result) == {
        "b1": (FillStatus.DROPPED, OutcomeReason.GAP),
        "s1": (FillStatus.DROPPED, OutcomeReason.GAP),
        "x1": (FillStatus.DROPPED, OutcomeReason.GAP),
    }
    assert core_of(result).cash == D(10000)
    assert core_of(result).quantity("SOXL") == 100


def test_contiguous_frame_is_not_a_gap() -> None:
    result = run([buy(1, "11")], frame(bar()), prev=T0)
    assert outcome_map(result)["b1"][0] is FillStatus.FILLED


def test_first_frame_without_previous_bar_is_not_a_gap() -> None:
    result = run([buy(1, "11")], frame(bar()), prev=None)
    assert outcome_map(result)["b1"][0] is FillStatus.FILLED


def test_order_is_gap_then_fill_then_valuation() -> None:

    result = run([buy(10, "11")], frame(bar(open_="10", close="10.5")), prev=T0)
    fill_cost = D("10.010") * 10 * (1 + D("0.001"))
    expected = D(10000) - fill_cost + D("10.5") * 110
    assert result.equity == expected


@pytest.mark.parametrize(
    ("session", "rates"),
    [
        (MarketSession.REGULAR, REGULAR),
        (MarketSession.PRE, EXTENDED),
        (MarketSession.AFTER, EXTENDED),
        (MarketSession.DAY, EXTENDED),
    ],
)
def test_session_of_bar_selects_cost_rates(session: MarketSession, rates: CostRates) -> None:
    fr = frame(bar(session=session), session=session)
    result = run([buy(10, "11", window=session)], fr)
    assert result.rates == rates
    assert PROFILE.for_session(session) == rates
    assert price_of(result, "b1") == D(10) * (1 + rates.impact)
    assert result.outcomes[0].fill is not None
    assert result.outcomes[0].fill.fee == D(10) * (1 + rates.impact) * 10 * rates.fee_bps / 10000


def test_fill_time_is_bar_end_for_conditional_orders() -> None:
    acct = account(SOXS=("5", "50"))
    orders = [buy(1, "11"), stop(1, "10.5", symbol="SOXS")]
    result = run(orders, frame(bar(), bar("SOXS", low="9", seq=2)), acct)
    fills = [o.fill for o in result.outcomes if o.fill is not None]
    assert len(fills) == 2
    assert all(f.filled_at == T0 + MINUTE for f in fills)


def test_every_order_is_conditional() -> None:
    assert buy(1, "1").is_conditional
    assert stop(1, "1").is_conditional
    with pytest.raises(InvalidValueError):
        FillOrder("m", "SOXL", Side.BUY, 1, book=Book.CORE, session_window=REG)
    with pytest.raises(InvalidValueError):
        FillOrder("m", "SOXL", Side.SELL, 1, book=Book.CORE, session_window=REG)


def test_stop_hit_symbol_keeps_only_stop_sells() -> None:
    orders = [
        buy(1, "11", oid="b1"),
        sell(1, "9", oid="s1"),
        stop(1, "9.5", oid="x1"),
        buy(1, "11", symbol="SOXS", oid="b2"),
    ]
    fr = frame(bar(low="9.4"), bar("SOXS", seq=2))
    status = outcome_map(run(orders, fr))
    assert status["b1"] == (FillStatus.DROPPED, OutcomeReason.STOP_SUPERSEDED)
    assert status["s1"] == (FillStatus.DROPPED, OutcomeReason.STOP_SUPERSEDED)
    assert status["x1"][0] is FillStatus.FILLED
    assert status["b2"][0] is FillStatus.FILLED


def test_stop_not_hit_leaves_other_orders() -> None:
    orders = [buy(1, "11", oid="b1"), stop(1, "9.5", oid="x1")]
    status = outcome_map(run(orders, frame(bar(low="9.6"))))
    assert status["b1"][0] is FillStatus.FILLED
    assert status["x1"] == (FillStatus.UNFILLED, OutcomeReason.NOT_TOUCHED)


def test_limit_buys_are_processed_before_sells() -> None:

    acct = account("0", SOXS=("10", "100"))
    orders = [sell(10, "9", symbol="SOXS", oid="s1"), buy(1, "11", oid="b1")]
    fr = frame(bar(), bar("SOXS", seq=2))
    status = outcome_map(run(orders, fr, acct, reinvest=True))
    assert status["b1"] == (FillStatus.REJECTED, OutcomeReason.INSUFFICIENT_CASH)
    assert status["s1"][0] is FillStatus.FILLED


def test_buy_before_sell_lets_same_bar_sell_use_bought_shares() -> None:
    orders = [sell(5, "9", oid="s1"), buy(5, "11", oid="b1")]
    status = outcome_map(run(orders, frame(bar()), account("1000")))
    assert status == {
        "b1": (FillStatus.FILLED, None),
        "s1": (FillStatus.FILLED, None),
    }


def test_buys_keep_placement_order_among_themselves() -> None:
    orders = [buy(60, "11", oid="b1"), buy(60, "11", oid="b2")]
    status = outcome_map(run(orders, frame(bar()), account("1000")))
    assert status["b1"][0] is FillStatus.FILLED
    assert status["b2"] == (FillStatus.REJECTED, OutcomeReason.INSUFFICIENT_CASH)


def test_outcomes_follow_processing_order() -> None:
    orders = [stop(1, "5", symbol="SOXS", oid="x1"), sell(1, "9", oid="s1"), buy(1, "11")]
    fr = frame(bar(), bar("SOXS", seq=2))
    acct = account(SOXL=("10", "90"), SOXS=("10", "90"))
    assert [o.order_id for o in run(orders, fr, acct).outcomes] == ["b1", "x1", "s1"]


@pytest.mark.parametrize(
    "the_bar",
    [
        bar(open_="0", low="0", close="1"),
        bar(volume="0"),
        bar(start=T0 - MINUTE),
    ],
    ids=["open-zero", "volume-zero", "stale"],
)
def test_invalid_bar_rejects_order(the_bar: Bar) -> None:
    result = run([buy(1, "11")], frame(the_bar))
    assert outcome_map(result) == {"b1": (FillStatus.REJECTED, OutcomeReason.INVALID_BAR)}


def test_missing_bar_rejects_order() -> None:
    result = run([buy(1, "11", symbol="SOXS")], frame(bar()))
    assert outcome_map(result) == {"b1": (FillStatus.REJECTED, OutcomeReason.INVALID_BAR)}


def test_impact_and_fee_formulas() -> None:
    assert REGULAR.impact == D("0.001")
    assert EXTENDED.impact == D("0.003")
    assert REGULAR.fee(D("100.1")) == D("0.1001")


def test_fill_amount_and_fee() -> None:
    result = run([buy(10, "11")], frame(bar(open_="10")))
    fill = result.outcomes[0].fill
    assert fill is not None
    assert (fill.price, fill.amount, fill.fee) == (D("10.010"), D("100.100"), D("0.1001000"))


def test_stop_sell_ignores_limit_rule() -> None:

    result = run([stop(1, "5")], frame(bar(open_="20", high="25", low="19")))
    assert outcome_map(result)["x1"] == (FillStatus.UNFILLED, OutcomeReason.NOT_TOUCHED)


def test_stop_and_limit_on_one_order_is_refused() -> None:
    with pytest.raises(InvalidValueError):
        FillOrder("x", "SOXL", Side.SELL, 1, D(9), D(8), book=Book.CORE, session_window=REG)
    with pytest.raises(InvalidValueError):
        FillOrder("x", "SOXL", Side.BUY, 1, stop_price=D(8), book=Book.CORE, session_window=REG)
