from decimal import Decimal

from money_maker.matching.market import Bar

_ONE = Decimal(1)


def buy_price(bar: Bar, limit: Decimal, impact: Decimal) -> Decimal | None:
    at_open = bar.open * (_ONE + impact)
    if at_open <= limit:
        return at_open
    if bar.low * (_ONE + impact) <= limit:
        return limit
    return None


def sell_price(bar: Bar, limit: Decimal, impact: Decimal) -> Decimal | None:
    at_open = bar.open * (_ONE - impact)
    if at_open >= limit:
        return at_open
    if bar.high * (_ONE - impact) >= limit:
        return limit
    return None


def stop_sell_price(bar: Bar, stop: Decimal, impact: Decimal) -> Decimal | None:
    if bar.low > stop:
        return None
    return min(bar.open, stop) * (_ONE - impact)


def stop_touched(bar: Bar, stop: Decimal) -> bool:
    return bar.low <= stop
