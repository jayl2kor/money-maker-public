from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from types import MappingProxyType
from typing import Final, Literal, assert_never

from pydantic import JsonValue, TypeAdapter

from money_maker.strategy.contracts.wire import Contract, Symbol

type QuantityMode = Literal["whole", "adjusted_fractional"]
type Tag = Literal[
    "reference_buy",
    "reference_stop",
    "reference_profit",
    "reference_exit",
    "reference_session",
    "multiframe_buy",
    "multiframe_profit",
    "multiframe_stop",
    "multiframe_timeout",
    "inventory_age_sell",
    "stop_loss_1",
    "stop_loss_2",
    "stop_loss_3",
    "risk_reentry",
    "initial",
    "rebalance",
    "harvest_sell",
    "harvest_buy",
    "risk_stop",
    "rotation_buy",
    "rotation_sell",
    "rotation_stress_buy",
]
type MarketPhase = Literal["overnight", "premarket", "regular", "aftermarket"]

_STEPS: Final[Mapping[str, Decimal]] = MappingProxyType(
    {"whole": Decimal(1), "adjusted_fractional": Decimal("0.000000000001")}
)


def quantity_step(mode: QuantityMode) -> Decimal:

    return _STEPS[mode]


def round_quantity(value: Decimal, mode: QuantityMode, *, upward: bool = False) -> Decimal:

    return value.quantize(_STEPS[mode], rounding=ROUND_CEILING if upward else ROUND_FLOOR)


@dataclass(frozen=True, slots=True)
class TradingCosts:
    commission: Decimal = Decimal(0)
    impact: Decimal = Decimal(0)

    @property
    def round_trip_pct(self) -> Decimal:

        return (
            (1 + self.impact) * (1 + self.commission) / ((1 - self.impact) * (1 - self.commission))
            - 1
        ) * 100


@dataclass(frozen=True, slots=True)
class Ladder:
    levels: int = 1
    step_pct: Decimal = Decimal(0)


@dataclass(frozen=True, slots=True)
class BuyBudget:
    symbol: Symbol
    budget: Decimal
    tag: Tag
    minimum_notional: Decimal = Decimal(0)
    reserve_cash: Decimal = Decimal(0)
    position_limit: Decimal | None = None
    limit_price: Decimal | None = None
    ladder: Ladder = Ladder()

    def affordable_quantity(
        self,
        cash: Decimal,
        share_cost: Decimal,
        position_value: Decimal,
        quantity_mode: QuantityMode = "whole",
    ) -> Decimal:

        available = min(max(Decimal(0), cash - self.reserve_cash), self.budget)
        if self.position_limit is not None:
            available = min(available, max(Decimal(0), self.position_limit - position_value))
        quantity = round_quantity(available / share_cost, quantity_mode)
        return quantity if quantity * share_cost >= self.minimum_notional else Decimal(0)


@dataclass(frozen=True, slots=True)
class BuyQuantity:
    symbol: Symbol
    quantity: Decimal
    tag: Tag
    limit_price: Decimal | None = None
    minimum_notional: Decimal = Decimal(0)
    level: int = 1
    levels: int = 1


@dataclass(frozen=True, slots=True)
class SellQuantity:
    symbol: Symbol
    quantity: Decimal
    tag: Tag
    minimum_price: Decimal = Decimal(0)
    limit_price: Decimal | None = None
    ladder: Ladder = Ladder()
    minimum_notional: Decimal = Decimal(0)
    level: int = 1
    levels: int = 1
    stop_price: Decimal | None = None


type Intent = BuyBudget | BuyQuantity | SellQuantity


@dataclass(frozen=True, slots=True)
class Execution:
    symbol: Symbol
    side: Literal["buy", "sell"]
    quantity: Decimal
    price: Decimal
    fee: Decimal
    tag: Tag
    quantity_mode: QuantityMode = "whole"


class IntentRecord(Contract):
    kind: Literal["buy_budget", "buy_quantity", "sell_quantity"]
    details: dict[str, JsonValue]


_INTENT: Final = TypeAdapter[Intent](Intent)
_DETAILS: Final = TypeAdapter(dict[str, JsonValue])


def intent_record(intent: Intent) -> IntentRecord:

    match intent:
        case BuyBudget():
            kind = "buy_budget"
        case BuyQuantity():
            kind = "buy_quantity"
        case SellQuantity():
            kind = "sell_quantity"
        case _:
            assert_never(intent)
    details = _DETAILS.validate_python(_INTENT.dump_python(intent, mode="json"))
    return IntentRecord(kind=kind, details=details)


class Decision(Contract):
    mode: Literal["shadow"] = "shadow"
    market_session: MarketPhase = "regular"
    at: datetime
    intents: tuple[IntentRecord, ...]
    cash: Decimal
    equity: Decimal
    reference_equity: Decimal
    soxl_quantity: Decimal
    soxs_quantity: Decimal
    simulated_fills: int
    long_pct: Decimal
    inverse_pct: Decimal
