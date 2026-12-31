class MoneyMakerError(Exception):
    pass


class InvalidValueError(MoneyMakerError, ValueError):
    pass


class CalendarError(MoneyMakerError):
    pass
