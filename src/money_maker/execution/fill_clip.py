from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, localcontext

from money_maker.core.numbers import DECIMAL_CONTEXT
from money_maker.execution.fill_types import FillOrder, FillStatus, OrderOutcome, outcome
from money_maker.execution.paper_account import PaperAccount
from money_maker.matching.books import BookPolicy
from money_maker.matching.costs import CostRates
from money_maker.matching.funding import funding_capacity
from money_maker.matching.market import BarFrame, Side
from money_maker.matching.rules import OutcomeReason, quote, valid_bar

_ZERO = Decimal(0)
_ONE = Decimal(1)


@dataclass(frozen=True, slots=True)
class ClipResult:
    orders: tuple[FillOrder, ...]
    clipped: frozenset[str]
    dropped: tuple[OrderOutcome, ...]


@dataclass(frozen=True, slots=True)
class _Budget:
    cash: Decimal
    capacity: tuple[tuple[str, Decimal], ...]

    def left(self, symbol: str) -> Decimal | None:
        return dict(self.capacity).get(symbol)

    def spend(self, symbol: str, quantity: Decimal, cash: Decimal) -> "_Budget":
        left = dict(self.capacity)
        if symbol in left:
            left[symbol] -= quantity
        return _Budget(self.cash - cash, tuple(left.items()))


def clip_book(  # noqa: PLR0913
    orders: tuple[FillOrder, ...],
    account: PaperAccount,
    *,
    policy: BookPolicy,
    frame: BarFrame,
    rates: CostRates,
    shared_used: Mapping[str, Decimal],
) -> ClipResult:
    with localcontext(DECIMAL_CONTEXT):
        return _clip(
            orders, account, policy=policy, frame=frame, rates=rates, shared_used=shared_used
        )


def _clip(  # noqa: PLR0913
    orders: tuple[FillOrder, ...],
    account: PaperAccount,
    *,
    policy: BookPolicy,
    frame: BarFrame,
    rates: CostRates,
    shared_used: Mapping[str, Decimal],
) -> ClipResult:
    budget = _Budget(account.cash, _capacities(policy, frame, shared_used))
    kept: list[FillOrder] = []
    clipped: set[str] = set()
    dropped: list[OrderOutcome] = []
    for order in orders:
        bar = frame.bar_for(order.symbol)
        price = quote(order, bar, rates.impact) if bar and valid_bar(bar, frame) else None
        if price is None:
            kept.append(order)
            continue
        unit = price * (_ONE + rates.commission) if order.side is Side.BUY else _ZERO
        quantity = _clipped_quantity(order, account, budget, unit)
        if quantity <= 0:
            dropped.append(outcome(order, FillStatus.DROPPED, OutcomeReason.CLIPPED))
            continue
        if quantity < order.quantity:
            clipped.add(order.order_id)
        kept.append(order.with_quantity(quantity))
        budget = budget.spend(order.symbol, Decimal(quantity), Decimal(quantity) * unit)
    return ClipResult(tuple(kept), frozenset(clipped), tuple(dropped))


def _capacities(
    policy: BookPolicy, frame: BarFrame, shared_used: Mapping[str, Decimal]
) -> tuple[tuple[str, Decimal], ...]:
    if policy.participation is None:
        return ()
    return tuple(
        (
            bar.symbol,
            max(_ZERO, bar.volume * policy.participation - shared_used.get(bar.symbol, _ZERO)),
        )
        for bar in frame.bars
    )


def _clipped_quantity(
    order: FillOrder, account: PaperAccount, budget: _Budget, unit: Decimal
) -> int:
    limits = [Decimal(order.quantity)]
    if order.funding is not None:
        limits.append(funding_capacity(order.funding, unit))
    left = budget.left(order.symbol)
    if left is not None:
        limits.append(left)
    if order.side is Side.BUY:
        limits.append(budget.cash / unit)
    else:
        limits.append(account.quantity(order.symbol))
    return int(min(limits).to_integral_value(rounding=ROUND_FLOOR))
