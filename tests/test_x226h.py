import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.demo import HOURS, main, opening
from money_maker.strategy.signals import Plan, Target
from money_maker.strategy.x226h import profile

D = Decimal


def test_preserves_scheduled_exit_for_both_branches() -> None:
    decision = opening(True)
    for previous in (D("100"), D("91")):
        for held in (True, False):
            plan = decision.switch.plan(held, D("100"), previous)
            assert tuple(t.reason for t in plan.schedule[0]) == ("open", "close")
    assert decision.switch.plan(False, D(100), D("91.01")).rules(0).stop == 600
    assert decision.switch.plan(False, D(100), D(91)).rules(0).stop == 1000
    with pytest.raises(InvalidValueError):
        decision.switch.plan(False, D(100), D(101))


@pytest.mark.parametrize(("native", "effective"), [(600, 800), (1000, 1000)])
def test_stop_only_changes_after_matching_fill(native: int, effective: int) -> None:
    decision = opening(True)
    assert decision.stop(0, 5, before=native, reason="open", asset=0) == effective
    assert decision.stop(0, 5, before=native, reason="open", asset=1) == native
    assert decision.stop(0, 5, before=native, reason="other", asset=0) == native
    assert opening(False).stop(0, 5, before=native, reason="open", asset=0) == native
    with pytest.raises(InvalidValueError):
        decision.stop(0, 4, before=native, reason="open", asset=0)
    with pytest.raises(InvalidValueError):
        decision.stop(0, 5, before=500, reason="open", asset=0)


def test_confirmation_uses_latest_available_vote() -> None:
    base = opening(False).switch
    vote = Target(4, 0, 2000)
    other = Target(3, 1, 2000)
    future = Target(5, 0, 2000)
    for row in ((), (other, future), (replace(vote, bps=0),)):
        assert profile(base, (HOURS,), Plan((row,))).entries == (None,)
    assert profile(base, (HOURS,), Plan(((other, vote),))).entries[0] is not None
    assert len(base.primary.schedules[0].schedule[0]) == 3


def test_preserves_close_retries() -> None:
    base = opening(False).switch
    flat = base.primary.schedules[0]
    entry, early, close = flat.schedule[0]
    late = replace(early, at=HOURS.close - 31)
    updated = replace(flat, schedule=((entry, late, close),))
    primary = replace(base.primary, schedules=(updated, flat))
    result = profile(replace(base, primary=primary), (HOURS,), flat)
    assert result.switch.primary.schedules[0].schedule == updated.schedule


def test_rejects_inconsistent_inputs() -> None:
    base = opening(False).switch
    flat = base.primary.schedules[0]
    with pytest.raises(InvalidValueError):
        profile(replace(base, threshold=901), (HOURS,), flat)
    with pytest.raises(InvalidValueError):
        profile(base, (HOURS, HOURS), flat)
    with pytest.raises(InvalidValueError):
        profile(base, (replace(HOURS, regular=1),), flat)
    wrong = replace(flat, schedule=((Target(4, 1, 1000),),))
    primary = replace(base.primary, schedules=(wrong, flat))
    with pytest.raises(InvalidValueError):
        profile(replace(base, primary=primary), (HOURS,), flat)


def test_paper_scenarios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    main()
    rows = json.loads((tmp_path / "web/public/simulation.json").read_text())
    assert [r["key"] for r in rows] == ["confirmed", "unconfirmed", "decline"]
    assert [r["stop"] for r in rows] == [800, 600, 800]
    assert [r["fills"][-1]["reason"] for r in rows] == ["close", "intraday", "stop"]
    for row in rows:
        assert len(row["points"]) == 390
        buy, sell = row["fills"]
        assert buy["side"] == "buy" and sell["side"] == "sell"
        assert buy["at"] == row["points"][5]["t"] < sell["at"]
        assert buy["quantity"] == sell["quantity"]
        assert D(row["fees"]) == D(buy["fee"]) + D(sell["fee"])
        assert D(row["pnl"]) == (D(sell["price"]) - D(buy["price"])) * buy["quantity"] - D(
            row["fees"]
        )
        assert D(row["points"][-1]["equity"]) == D(row["initial"]) + D(row["pnl"])
