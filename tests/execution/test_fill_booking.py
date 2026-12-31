from dataclasses import replace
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
from money_maker.matching.unsettled import UnsettledLot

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


def test_quantity_is_used_as_given_whole_shares() -> None:
    result = run([buy(7, "11")], frame(bar()))
    fill = result.outcomes[0].fill
    assert fill is not None
    assert fill.quantity == 7
    assert core_of(result).quantity("SOXL") == D(107)


def test_fractional_quantity_is_refused() -> None:
    with pytest.raises(InvalidValueError):
        FillOrder(
            "b",
            "SOXL",
            Side.BUY,
            D("1.5"),  # pyright: ignore[reportArgumentType]
            D(10),
            book=Book.CORE,
            session_window=REG,
        )


@pytest.mark.parametrize("qty", [0, -1])
def test_non_positive_quantity_is_rejected(qty: int) -> None:
    result = run([buy(qty, "11")], frame(bar()))
    assert outcome_map(result)["b1"] == (FillStatus.REJECTED, OutcomeReason.QUANTITY)


def with_min(order: FillOrder, **minimum: Decimal) -> FillOrder:
    return replace(order, **minimum)  # pyright: ignore[reportArgumentType]


def test_min_price_is_per_order_and_rejects_sells_below_it() -> None:

    result = run([with_min(sell(1, "9"), min_price=D("9.991"))], frame(bar()))
    assert outcome_map(result)["s1"] == (FillStatus.REJECTED, OutcomeReason.MIN_PRICE)
    ok = run([with_min(sell(1, "9"), min_price=D("9.990"))], frame(bar()))
    assert outcome_map(ok)["s1"][0] is FillStatus.FILLED


def test_min_notional_is_per_order_and_counts_the_fee() -> None:

    result = run([with_min(buy(2, "11"), min_notional=D("20.04003"))], frame(bar()))
    assert outcome_map(result)["b1"] == (FillStatus.REJECTED, OutcomeReason.MIN_NOTIONAL)
    ok = run([with_min(buy(2, "11"), min_notional=D("20.04002"))], frame(bar()))
    assert outcome_map(ok)["b1"][0] is FillStatus.FILLED


def test_minimums_belong_to_one_side_and_not_to_the_config() -> None:
    with pytest.raises(InvalidValueError):
        with_min(sell(1, "9"), min_notional=D(20))
    with pytest.raises(InvalidValueError):
        with_min(buy(1, "11"), min_price=D(9))
    assert set(FillConfig.__dataclass_fields__) == {"costs"}


def test_sell_more_than_held_is_rejected() -> None:
    result = run([sell(101, "9")], frame(bar()))
    assert outcome_map(result)["s1"] == (FillStatus.REJECTED, OutcomeReason.INSUFFICIENT_HOLDING)
    stop_result = run([stop(101, "11")], frame(bar()))
    assert outcome_map(stop_result)["x1"][1] is OutcomeReason.INSUFFICIENT_HOLDING


def test_cash_shortfall_counts_the_fee() -> None:

    short = run([buy(10, "11")], frame(bar()), account("100.2000"))
    assert outcome_map(short)["b1"] == (FillStatus.REJECTED, OutcomeReason.INSUFFICIENT_CASH)
    exact = run([buy(10, "11")], frame(bar()), account("100.2001"))
    assert outcome_map(exact)["b1"][0] is FillStatus.FILLED
    assert core_of(exact).cash == 0


def test_rejected_orders_leave_the_account_unchanged() -> None:
    acct = account("5", SOXL=("1", "9"))
    result = run([buy(10, "11"), sell(2, "9")], frame(bar()), acct)
    assert core_of(result).cash == acct.cash
    assert core_of(result).holdings == acct.holdings


def unsettled_account() -> PaperAccount:
    return PaperAccount(
        cash=D("50"),
        unsettled=(UnsettledLot("lot", date(2026, 12, 4), D("100")),),
    )


def test_unsettled_proceeds_are_not_buyable_by_default() -> None:
    result = run([buy(10, "11")], frame(bar()), unsettled_account())
    assert outcome_map(result)["b1"] == (FillStatus.REJECTED, OutcomeReason.INSUFFICIENT_CASH)


def test_reinvest_unsettled_spends_cash_then_shrinks_the_lot() -> None:

    result = run([buy(10, "11")], frame(bar()), unsettled_account(), reinvest=True)
    assert outcome_map(result)["b1"][0] is FillStatus.FILLED
    assert core_of(result).cash == 0
    assert core_of(result).unsettled == (UnsettledLot("lot", date(2026, 12, 4), D("49.7999")),)
    assert result.books.state(Book.CORE).buyable_cash == D("49.7999")


def test_buy_books_cash_and_cost_with_fee() -> None:
    result = run([buy(10, "11")], frame(bar()), account("1000", SOXL=("10", "90")))
    assert core_of(result).cash == D("1000") - D("100.2001")
    assert core_of(result).holding("SOXL") == Holding("SOXL", D(20), D("190.2001"))
    assert core_of(result).fees_paid == D("0.1001")


def test_sell_releases_average_cost_and_books_unsettled_proceeds() -> None:
    acct = account("0", SOXL=("40", "400"))
    result = run([sell(10, "9")], frame(bar(open_="10")), acct)
    fill = result.outcomes[0].fill
    assert fill is not None
    amount = D("9.990") * 10
    fee = amount * 10 / 10000
    assert core_of(result).holding("SOXL") == Holding("SOXL", D(30), D(300))
    assert core_of(result).realized_pnl == amount - fee - D(100)
    assert core_of(result).unsettled == (
        UnsettledLot(f"s1:{(T0 + MINUTE).isoformat()}", date(2026, 12, 4), amount - fee),
    )
    assert core_of(result).cash == 0
    assert fill.settle_date == date(2026, 12, 4)


def test_selling_whole_position_keeps_a_zero_leg() -> None:

    acct = account("0", SOXL=("3", "100"))
    result = run([sell(3, "9")], frame(bar()), acct)
    assert core_of(result).holding("SOXL") == Holding("SOXL", D(0), D(0))
    assert core_of(result).quantity("SOXL") == 0


def test_unsettled_becomes_cash_on_settlement_day() -> None:
    lot = UnsettledLot("lot", date(2026, 12, 4), D("100"))
    acct = PaperAccount(cash=D(0), unsettled=(lot,))
    before = run([], frame(bar()), acct)
    assert core_of(before).unsettled == (lot,)
    next_day = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)
    fr = frame(
        bar(start=next_day, trading_day=date(2026, 12, 4)),
        start=next_day,
        trading_day=date(2026, 12, 4),
    )
    after = run([], fr, acct)
    assert core_of(after).unsettled == ()
    assert core_of(after).cash == D(100)


def test_settled_cash_is_usable_in_the_same_bar() -> None:
    lot = UnsettledLot("lot", date(2026, 12, 3), D("200"))
    acct = PaperAccount(cash=D(0), unsettled=(lot,))
    result = run([buy(10, "11")], frame(bar()), acct)
    assert outcome_map(result)["b1"][0] is FillStatus.FILLED


def test_fill_basis_records_symbol_bar_end_and_ingest_seq() -> None:
    result = run([buy(1, "11")], frame(bar(seq=4242)))
    fill = result.outcomes[0].fill
    assert fill is not None
    assert (fill.symbol, fill.bar_end, fill.ingest_seq) == ("SOXL", T0 + MINUTE, 4242)
