"""X226H opening and exit rules."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

from money_maker.core.errors import InvalidValueError
from money_maker.strategy.signals import Actions, Branch, Hours, Plan, Switch, Target

NAME: Final = "X226H"


@dataclass(frozen=True, slots=True)
class Profile:
    switch: Switch
    entries: tuple[Target | None, ...]

    def stop(
        self,
        i: int,
        j: int,
        *,
        before: int,
        reason: str,
        asset: int | None,
    ) -> int:
        """Adjust the native stop only after a matching opening fill."""
        entry = self.entries[i]
        if entry is None or reason != entry.reason or asset != entry.asset:
            return before
        if j <= entry.at or before not in (600, 1000):
            raise InvalidValueError("unexpected X226H opening fill or native stop")
        return max(before, 800)


def _agreement(alternate: Plan, i: int, h: Hours, votes: Actions) -> Target | None:
    row = alternate.schedule[i]

    if not alternate.rules(i).stop or not row or not row[0].bps:
        return None
    entry = row[0]
    if entry.at != h.regular + 4:
        raise InvalidValueError("unexpected opening minute")
    vote = next((o for o in reversed(votes) if o.at <= entry.at), None)
    if vote is None or not vote.bps or vote.asset != entry.asset:
        return None
    return entry


def _keep_position(row: Actions, h: Hours, entry: Target | None) -> Actions:
    if entry is None or not row or not row[0].bps:
        return row
    if (row[0].at, row[0].asset) != (entry.at, entry.asset):
        raise InvalidValueError("inconsistent opening signals")

    for k, order in enumerate(row):
        if order.reason == "intraday" and not order.bps and order.at < h.close - 31:
            return row[:k] + row[k + 1 :]
    return row


def profile(base: Switch, hours: tuple[Hours, ...], confirmation: Plan) -> Profile:
    """Use the latest confirmation available at the fifth minute close."""
    if (
        len(confirmation.schedule) != len(hours)
        or base.threshold != 900
        or any(
            trial.calm is not None or any(len(p.schedule) != len(hours) for p in trial.schedules)
            for trial in (base.primary, base.alternate)
        )
    ):
        raise InvalidValueError("expected aligned execution and confirmation schedules")
    alternate = base.alternate.schedules[0]
    entries = tuple(
        _agreement(alternate, i, h, confirmation.schedule[i]) for i, h in enumerate(hours)
    )

    def adjust(plan: Plan) -> Plan:
        rows = tuple(
            _keep_position(row, hours[i], entries[i]) for i, row in enumerate(plan.schedule)
        )
        return replace(plan, schedule=rows)

    def branch(trial: Branch) -> Branch:
        flat, held = trial.schedules
        return replace(trial, schedules=(adjust(flat), adjust(held)))

    primary = branch(base.primary)
    switch = replace(
        base, schedules=primary.schedules, primary=primary, alternate=branch(base.alternate)
    )
    return Profile(switch, entries)
