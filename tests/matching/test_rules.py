from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.matching.rules import (
    FillCheck,
    OutcomeReason,
    processing_order,
    quote,
    reject_reason,
    stop_priority,
    valid_bar,
)

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Intent:
    name: str
    symbol: str
    side: Side
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None


def bar(symbol: str = "SOXL", low: str = "9.5", volume: str = "100") -> Bar:
    return Bar(
        symbol,
        T0,
        T0 + MINUTE,
        date(2026, 12, 3),
        MarketSession.REGULAR,
        D(10),
        D(11),
        D(low),
        D(10),
        D(volume),
        1,
    )


def frame(*bars: Bar) -> BarFrame:
    return BarFrame(T0, T0 + MINUTE, date(2026, 12, 3), MarketSession.REGULAR, bars)


def test_valid_bar_needs_open_volume_and_frame_time() -> None:

    assert valid_bar(bar(), frame(bar()))
    assert valid_bar(bar(volume="1"), frame(bar()))
    assert not valid_bar(bar(volume="0"), frame(bar()))


def test_quote_uses_stop_rule_before_limit_rule() -> None:
    assert quote(Intent("b", "SOXL", Side.BUY, D(11)), bar(), D(0)) == D(10)
    assert quote(Intent("s", "SOXL", Side.SELL, D(12)), bar(), D(0)) is None
    assert quote(Intent("x", "SOXL", Side.SELL, None, D("9.6")), bar(), D(0)) == D("9.6")


def test_stop_priority_and_processing_order() -> None:

    orders = (
        Intent("s1", "SOXL", Side.SELL, D(9)),
        Intent("x1", "SOXL", Side.SELL, None, D("9.6")),
        Intent("b2", "SOXS", Side.BUY, D(11)),
    )
    kept, superseded = stop_priority(orders, frame(bar(), bar("SOXS")))
    assert [o.name for o in kept] == ["x1", "b2"]
    assert [o.name for o in superseded] == ["s1"]
    assert [o.name for o in processing_order(orders)] == ["b2", "s1", "x1"]


def check(**changes: object) -> FillCheck:
    base = FillCheck(
        side=Side.BUY,
        quantity=D(5),
        price=D(10),
        notional_with_fee=D(50),
        held=D(0),
        buyable=D(50),
        used=D(0),
        volume=D(1000),
        participation=D("0.01"),
        min_price=None,
        min_notional=None,
    )
    values = {name: getattr(base, name) for name in FillCheck.__dataclass_fields__}
    return FillCheck(**{**values, **changes})  # pyright: ignore[reportArgumentType]


def test_reject_reason_order_of_checks() -> None:

    assert reject_reason(check()) is None
    assert reject_reason(check(used=D(5))) is None
    assert reject_reason(check(used=D(6))) is OutcomeReason.PARTICIPATION
    assert reject_reason(check(quantity=D(0))) is OutcomeReason.QUANTITY
    assert reject_reason(check(buyable=D("49.99"))) is OutcomeReason.INSUFFICIENT_CASH
    assert reject_reason(check(side=Side.SELL, held=D(4))) is OutcomeReason.INSUFFICIENT_HOLDING
    assert reject_reason(check(min_notional=D(51))) is OutcomeReason.MIN_NOTIONAL
    assert reject_reason(check(side=Side.SELL, held=D(9), min_price=D(11))) is (
        OutcomeReason.MIN_PRICE
    )
    assert reject_reason(check(participation=None, used=D(10**6))) is None


def test_quote_refuses_an_order_without_limit_or_stop() -> None:
    with pytest.raises(InvalidValueError):
        quote(Intent("m", "SOXL", Side.BUY), bar(), D(0))
