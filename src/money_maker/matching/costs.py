from dataclasses import dataclass
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import parse_amount
from money_maker.matching.market import MarketSession

BPS_DENOMINATOR = Decimal(10000)
_TWO = Decimal(2)


@dataclass(frozen=True, slots=True)
class CostRates:
    fee_bps: Decimal
    slippage_bps: Decimal
    spread_bps: Decimal

    def __post_init__(self) -> None:
        for name in ("fee_bps", "slippage_bps", "spread_bps"):
            value = parse_amount(getattr(self, name), field=name)
            if value < 0:
                msg = f"{name} must be >= 0, got {value}"
                raise InvalidValueError(msg)

    @property
    def impact(self) -> Decimal:

        return (self.slippage_bps + self.spread_bps / _TWO) / BPS_DENOMINATOR

    @property
    def commission(self) -> Decimal:

        return self.fee_bps / BPS_DENOMINATOR

    def fee(self, notional: Decimal) -> Decimal:

        return notional * self.commission


@dataclass(frozen=True, slots=True)
class CostProfile:
    regular: CostRates
    extended: CostRates

    @classmethod
    def uniform(cls, rates: CostRates) -> "CostProfile":
        return cls(regular=rates, extended=rates)

    def for_session(self, session: MarketSession) -> CostRates:
        return self.regular if session is MarketSession.REGULAR else self.extended

    @property
    def max_fee_bps(self) -> Decimal:
        return max(self.regular.fee_bps, self.extended.fee_bps)
