"""Run deterministic paper scenarios with synthetic one-minute bars."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final

from money_maker.core.calendar import XnysCalendar
from money_maker.core.errors import InvalidValueError
from money_maker.execution.fill_model import BarFillModel
from money_maker.execution.fill_types import FillConfig, FillOrder, SimFill
from money_maker.execution.paper_account import PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.risk import OrderIntent, RiskContext, check_intent
from money_maker.matching.books import Book, BookPolicy, CapMode
from money_maker.matching.costs import CostProfile, CostRates
from money_maker.matching.market import Bar, BarFrame, MarketSession, Side
from money_maker.strategy.signals import Branch, Hours, Plan, Policy, Switch, Target
from money_maker.strategy.x226h import Profile, profile

D = Decimal
OPEN: Final = datetime(2025, 1, 8, 14, 30, tzinfo=UTC)
HOURS: Final = Hours(OPEN.date(), 0, 0, 0, 390, 390, 0)
SYMBOL: Final = "SOXL"
CASH: Final = D("10000")
RATES: Final = CostRates(fee_bps=D(5), slippage_bps=D(2), spread_bps=D(2))
POLICIES: Final = (BookPolicy(Book.CORE, CapMode.REJECT, D("0.01")),)
SESSION: Final = MarketSession.REGULAR


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    confirmed: bool
    stress: bool = False


SCENARIOS: Final = (
    Scenario("confirmed", True),
    Scenario("unconfirmed", False),
    Scenario("decline", True, True),
)


def opening(confirmed: bool) -> Profile:
    """Supply a synthetic base schedule and an independent confirmation."""
    row = (Target(4, 0, 2000, "open"), Target(95, 0, 0, "intraday"), Target(380, 0, 0, "close"))
    flat = Plan((row,), Policy(stop=600))
    fallback = Plan((row,), Policy(stop=1000))
    primary = Branch((flat, flat), clock_attempts=1, multiple=1)
    alternate = Branch((fallback, fallback), clock_attempts=1, multiple=1)
    switch = Switch(
        schedules=primary.schedules,
        clock_attempts=1,
        multiple=1,
        primary=primary,
        alternate=alternate,
        threshold=900,
    )
    vote = Target(4, 0 if confirmed else 1, 2000)
    return profile(switch, (HOURS,), Plan(((vote,),)))


def price(minute: int, stress: bool) -> Decimal:
    """A deterministic path in cents. No historical prices are read."""
    wave = abs(minute % 38 - 19) * 2 + abs(minute % 14 - 7)
    trend = minute - 2 * min(75, max(0, minute - 42))
    if stress:
        trend -= 10 * min(55, max(0, minute - 55))
    return D(5000 + trend + wave) / 100


def frame_at(index: int, stress: bool) -> BarFrame:
    start = OPEN + timedelta(minutes=index)
    end = start + timedelta(minutes=1)
    left, right = price(index, stress), price(index + 1, stress)
    bar = Bar(
        SYMBOL,
        start,
        end,
        OPEN.date(),
        SESSION,
        left,
        max(left, right) + D("0.02"),
        min(left, right) - D("0.02"),
        right,
        D(50000),
        index + 1,
    )
    return BarFrame(start, end, OPEN.date(), SESSION, (bar,))


def order_after(bar: Bar, account: PaperAccount, target: Target) -> FillOrder:
    side = Side.BUY if target.bps else Side.SELL
    held = account.quantity(SYMBOL)
    quantity = int(CASH * target.bps / 10000 / bar.close) if target.bps else int(held)
    limit = bar.close + (D("0.10") if target.bps else D("-0.10"))
    intent = OrderIntent(Book.CORE, SYMBOL, side, quantity, limit, SESSION)
    context = RiskContext(
        now=bar.bar_end,
        session_running=True,
        manual_stop=False,
        ledger_writable=True,
        last_bar_end=bar.bar_end,
        last_close=bar.close,
        open_case_symbols=frozenset(),
        holdings_match=True,
        total_budget=CASH,
        remaining_budget=account.cash,
        buying_power=account.cash,
        sellable=held,
        reserved_sell=D(0),
        fee_bps=RATES.fee_bps,
        daily_loss=max(D(0), -account.realized_pnl),
        baseline_equity=CASH,
        orders_last_minute=0,
        orders_today=int(held > 0),
    )
    verdict = check_intent(intent, context)
    if not verdict.passed:
        raise InvalidValueError(f"paper order refused: {verdict.reason}")
    return FillOrder(
        str(target.at),
        SYMBOL,
        side,
        quantity,
        limit,
        book=Book.CORE,
        session_window=SESSION,
        tag=target.reason,
    )


def fill_row(fill: SimFill) -> dict[str, str | int]:
    return {
        "at": fill.filled_at.isoformat(),
        "side": fill.side.value,
        "price": str(fill.price),
        "quantity": fill.quantity,
        "fee": str(fill.fee),
        "reason": fill.tag,
    }


def run(scenario: Scenario, model: BarFillModel) -> dict[str, object]:
    decision = opening(scenario.confirmed)
    plan = decision.switch.plan(False, CASH, CASH)
    targets = {order.at: order for order in plan.schedule[0]}
    stop = plan.rules(0).stop
    books = FillBooks(BookState(PaperAccount(CASH)))
    pending: tuple[FillOrder, ...] = ()
    points: list[dict[str, str]] = []
    fills: list[dict[str, str | int]] = []
    peak = CASH
    previous_end: datetime | None = None
    for i in range(HOURS.close):
        frame = frame_at(i, scenario.stress)
        bar = frame.bars[0]
        result = model.process_bar(books, POLICIES, pending, frame, prev_bar_end=previous_end)
        previous_end = bar.bar_end
        books, pending = result.books, ()
        account = books.core.account
        for outcome in result.outcomes:
            fill = outcome.fill
            if fill is None:
                raise InvalidValueError("expected a full synthetic fill")
            fills.append(fill_row(fill))
            if fill.side is Side.BUY:
                stop = decision.stop(0, i, before=stop, reason=fill.tag, asset=0)
        holding = account.holding(SYMBOL)
        held = holding is not None and holding.quantity > 0
        target = targets.get(i)
        if (
            holding is not None
            and held
            and bar.low * holding.quantity * 10000 <= holding.cost * (10000 - stop)
        ):
            target = Target(i, 0, 0, "stop")
        if target and bool(target.bps) != held:
            pending = (order_after(bar, account, target),)
        peak = max(peak, result.equity)
        points.append(
            {
                "t": bar.bar_end.isoformat(),
                "equity": str(result.equity),
                "drawdown": format((result.equity / peak - 1) * 100, ".3f"),
            }
        )
    if pending or books.core.account.quantity(SYMBOL) or len(fills) != 2:
        raise InvalidValueError("incomplete paper scenario")
    return summary(scenario, points, fills, stop, books.core.account)


def summary(
    scenario: Scenario,
    points: list[dict[str, str]],
    fills: list[dict[str, str | int]],
    stop: int,
    account: PaperAccount,
) -> dict[str, object]:
    return {
        "key": scenario.name,
        "points": points,
        "fills": fills,
        "stop": stop,
        "initial": str(CASH),
        "pnl": str(account.realized_pnl),
        "fees": str(account.fees_paid),
    }


def scenarios() -> list[dict[str, object]]:
    calendar = XnysCalendar(start=date(2025, 1, 1), end=date(2025, 1, 31))
    model = BarFillModel(FillConfig(CostProfile.uniform(RATES)), calendar)
    return [run(case, model) for case in SCENARIOS]


def main() -> None:
    out = Path("web/public/simulation.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(scenarios(), separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
