from dataclasses import dataclass
from decimal import Decimal, localcontext

from money_maker.core.calendar import Calendar
from money_maker.core.numbers import DECIMAL_CONTEXT
from money_maker.execution.fill_types import (
    FillConfig,
    FillOrder,
    FillStatus,
    OrderOutcome,
    SimFill,
    fill_key,
    outcome,
)
from money_maker.execution.paper_books import BookState
from money_maker.matching.books import BookPolicy, CapMode
from money_maker.matching.costs import CostRates
from money_maker.matching.market import Bar, BarFrame, Side
from money_maker.matching.rules import (
    FillCheck,
    OutcomeReason,
    processing_order,
    quote,
    reject_reason,
    stop_priority,
    valid_bar,
)
from money_maker.matching.settlement import settlement_date

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class BookJudgement:
    state: BookState
    outcomes: tuple[OrderOutcome, ...]
    used: tuple[tuple[str, Decimal], ...]


@dataclass(frozen=True, slots=True)
class BookJudge:
    config: FillConfig
    calendar: Calendar
    policy: BookPolicy
    frame: BarFrame
    rates: CostRates

    def judge(self, state: BookState, orders: tuple[FillOrder, ...]) -> BookJudgement:
        with localcontext(DECIMAL_CONTEXT):
            return self._judge_all(state, orders)

    def _judge_all(self, state: BookState, orders: tuple[FillOrder, ...]) -> BookJudgement:
        kept, superseded = stop_priority(orders, self.frame)
        used: dict[str, Decimal] = {}
        outcomes: list[OrderOutcome] = []
        for order in processing_order(kept):
            state, result = self._judge_one(state, order, used.get(order.symbol, _ZERO))
            if result.fill is not None:
                used[order.symbol] = used.get(order.symbol, _ZERO) + result.fill.quantity
            outcomes.append(result)
        dropped = (
            outcome(o, FillStatus.DROPPED, OutcomeReason.STOP_SUPERSEDED) for o in superseded
        )
        return BookJudgement(state, (*outcomes, *dropped), tuple(used.items()))

    def _reuses(self, state: BookState) -> bool:

        return state.reinvest_unsettled and self.policy.cap_mode is not CapMode.CLIP

    def _buyable(self, state: BookState) -> Decimal:
        return state.account.buyable_cash(reinvest_unsettled=self._reuses(state))

    def _judge_one(
        self, state: BookState, order: FillOrder, used: Decimal
    ) -> tuple[BookState, OrderOutcome]:
        bar = self.frame.bar_for(order.symbol)
        if bar is None or not valid_bar(bar, self.frame):
            return state, outcome(order, FillStatus.REJECTED, OutcomeReason.INVALID_BAR)
        price = quote(order, bar, self.rates.impact)
        if price is None:
            return state, outcome(order, FillStatus.UNFILLED, OutcomeReason.NOT_TOUCHED)
        quantity = Decimal(order.quantity)
        notional = price * quantity
        fee = self.rates.fee(notional)
        reason = reject_reason(
            FillCheck(
                side=order.side,
                quantity=quantity,
                price=price,
                notional_with_fee=notional + fee,
                held=state.account.quantity(order.symbol),
                buyable=self._buyable(state),
                used=used,
                volume=bar.volume,
                participation=self.policy.participation,
                min_price=order.min_price,
                min_notional=order.min_notional,
            )
        )
        if reason is not None:
            return state, outcome(order, FillStatus.REJECTED, reason)
        return self._apply(state, order, bar, price, (notional, fee))

    def _apply(
        self,
        state: BookState,
        order: FillOrder,
        bar: Bar,
        price: Decimal,
        cost: tuple[Decimal, Decimal],
    ) -> tuple[BookState, OrderOutcome]:
        notional, fee = cost
        quantity = Decimal(order.quantity)
        settle = None
        if order.side is Side.BUY:
            account = state.account.apply_buy(
                order.symbol, quantity, notional, fee, reinvest_unsettled=self._reuses(state)
            )
        else:
            settle = settlement_date(bar.trading_day, self.calendar)
            account = state.account.apply_sell(
                order.symbol,
                quantity,
                notional,
                fee,
                lot_id=fill_key(order.order_id, bar.bar_end),
                settle_date=settle,
            )
        fill = SimFill(
            order_id=order.order_id,
            book=order.book,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            price=price,
            amount=notional,
            fee=fee,
            filled_at=bar.bar_end,
            window_start=bar.bar_start,
            bar_end=bar.bar_end,
            ingest_seq=bar.ingest_seq,
            settle_date=settle,
            tag=order.tag,
            level=order.level,
            levels=order.levels,
        )
        new_state = BookState(account, state.reinvest_unsettled)
        return new_state, OrderOutcome(order.order_id, order.book, FillStatus.FILLED, fill=fill)
