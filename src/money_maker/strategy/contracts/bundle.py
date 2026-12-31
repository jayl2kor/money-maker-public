from datetime import date
from typing import Literal, Self

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from money_maker.core.errors import CalendarError, InvalidValueError
from money_maker.strategy.contracts.market import MarketSnapshot
from money_maker.strategy.contracts.options import OptionInputs
from money_maker.strategy.contracts.prepared import KINDS, Prepared
from money_maker.strategy.contracts.session import Session
from money_maker.strategy.contracts.wire import Contract

type MomentumPolicy = Literal["both", "repaired"]


def _is_both(value: MomentumPolicy) -> bool:
    return value == "both"


def _is_none(value: OptionInputs | None) -> bool:
    return value is None


def _fail(code: str) -> InvalidValueError:
    return InvalidValueError(code)


class Bundle(Contract):
    version: Literal[1] = 1
    day: date
    created_at: AwareDatetime
    baseline_sha256: str
    source: MarketSnapshot
    prepared: Prepared
    session: Session
    options: OptionInputs | None = Field(default=None, exclude_if=_is_none)
    momentum_policy: MomentumPolicy = Field(default="both", exclude_if=_is_both)

    @model_validator(mode="after")
    def prior_inputs(self) -> Self:

        day = self.day
        if self.options is not None and self.options.day != day:
            raise _fail("pair_live_option_date_invalid")
        if self.session.day != day or self.session.opening >= self.session.closing:
            raise _fail("pair_live_session_invalid")
        forecasts = self.prepared.forecast_map()
        if any(day not in forecasts.get(kind, {}) for kind in KINDS):
            raise _fail("pair_live_forecast_missing")
        for series in self.prepared.forecasts.series:
            for row in series.rows:
                if (
                    row.day == day
                    and row.forecast is not None
                    and (row.forecast.signal_day >= day or row.forecast.label_end >= day)
                ):
                    raise _fail("pair_live_future_forecast")
        return self

    @model_validator(mode="after")
    def prior_features(self) -> Self:

        day, prepared = self.day, self.prepared
        for features in (prepared.native, prepared.repaired):
            rows = [r for r in features.rows if r.day == day]
            required = features is prepared.repaired or self.momentum_policy == "both"
            if (
                (required and len(rows) != 1)
                or len(rows) > 1
                or any(row.signal_day >= day for row in rows)
            ):
                raise _fail("pair_live_momentum_missing")
        if len([r for r in prepared.reserves.rows if r.day == day]) != 1:
            raise _fail("pair_live_reserve_missing")
        market = [r for r in prepared.market.rows if r.day == day]
        if len(market) != 1:
            raise _fail("pair_live_market_input_missing")
        if any(r.signal_day >= day for r in market):
            raise _fail("pair_live_future_market_input")
        if any(r.previous_day >= day for r in prepared.pullbacks.rows if r.day == day):
            raise _fail("pair_live_future_pullback")
        return self


def parse_bundle(raw: bytes) -> Bundle:

    try:
        return Bundle.model_validate_json(raw)
    except (ValidationError, CalendarError) as exc:
        msg = f"bundle rejected: {exc}"
        raise InvalidValueError(msg) from exc


def dump_bundle(bundle: Bundle) -> bytes:

    return bundle.model_dump_json().encode()
