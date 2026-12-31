from datetime import date, timedelta
from typing import Self

from pydantic import AwareDatetime, model_validator

from money_maker.core.errors import InvalidValueError
from money_maker.strategy.contracts.wire import Model
from money_maker.strategy.xnys import calendar_through

_LOOKBACK = timedelta(days=150)


class OptionSignal(Model):
    observed_day: date
    day: date
    volume_z: float | None
    premium_z: float | None
    protection: float | None
    volume_companies: int
    premium_companies: int
    protection_companies: int


class Evidence(Model):
    path: str
    sha256: str


def _two_sessions_before(day: date) -> date | None:
    days = calendar_through(day.year).sessions_in_range(day - _LOOKBACK, day)
    return days[-3] if days and days[-1] == day else None


class OptionInputs(Model):
    day: date
    observed_day: date
    created_at: AwareDatetime
    signal: OptionSignal
    evidence: tuple[Evidence, ...]

    @model_validator(mode="after")
    def causal(self) -> Self:

        if (
            _two_sessions_before(self.day) != self.observed_day
            or self.signal.day != self.day
            or self.signal.observed_day != self.observed_day
        ):
            msg = f"pair_live_option_date_invalid: {self.day} observed {self.observed_day}"
            raise InvalidValueError(msg)
        return self
