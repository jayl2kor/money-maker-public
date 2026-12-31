from datetime import date

from pydantic import AwareDatetime

from money_maker.strategy.contracts.wire import Contract


class Session(Contract):
    day: date
    index: int
    opening: AwareDatetime
    closing: AwareDatetime
