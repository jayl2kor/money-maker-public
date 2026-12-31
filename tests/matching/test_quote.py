from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from money_maker.matching.market import Bar, MarketSession, Side
from money_maker.matching.rules import quote

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
IMPACT = D("0.001")


@dataclass(frozen=True)
class Intent:
    side: Side
    limit_price: Decimal | None
    stop_price: Decimal | None = None
    symbol: str = "SOXL"


def bar(open_: str, *, high: str | None = None, low: str | None = None) -> Bar:

    o = D(open_)
    bottom = D(low) if low else o
    return Bar(
        "SOXL",
        T0,
        T0 + timedelta(minutes=1),
        date(2026, 12, 3),
        MarketSession.REGULAR,
        o,
        D(high) if high else o,
        bottom,
        bottom,
        D(1000),
        1,
    )


@pytest.mark.parametrize(
    ("open_", "low", "limit", "expected"),
    [
        ("10", "10", "10.02", D("10.010")),
        ("10", "10", "10.010", D("10.010")),
        ("10.05", "9.9", "10", D("10")),
        ("10.05", "9.99", "10", D("10")),
        ("10.05", "10", "10", None),
        ("10", "10", "10.00", None),
    ],
)
def test_buy_price_rule(open_: str, low: str, limit: str, expected: Decimal | None) -> None:
    assert quote(Intent(Side.BUY, D(limit)), bar(open_, low=low), IMPACT) == expected


@pytest.mark.parametrize(
    ("open_", "high", "limit", "expected"),
    [
        ("10", "10", "9.98", D("9.990")),
        ("10", "10", "9.990", D("9.990")),
        ("9.9", "10.1", "10", D("10")),
        ("9.9", "10", "10", None),
    ],
)
def test_sell_price_rule(open_: str, high: str, limit: str, expected: Decimal | None) -> None:
    assert quote(Intent(Side.SELL, D(limit)), bar(open_, high=high, low="9.5"), IMPACT) == expected


@pytest.mark.parametrize(
    ("open_", "low", "stop_price", "expected"),
    [
        ("9.8", "9.6", "9.5", None),
        ("9.8", "9.5", "9.5", D("9.5") * D("0.999")),
        ("9.8", "9.4", "9.5", D("9.5") * D("0.999")),
        ("9.3", "9.2", "9.5", D("9.3") * D("0.999")),
    ],
)
def test_stop_sell_rule(open_: str, low: str, stop_price: str, expected: Decimal | None) -> None:
    intent = Intent(Side.SELL, None, D(stop_price))
    assert quote(intent, bar(open_, low=low, high="9.9"), IMPACT) == expected
