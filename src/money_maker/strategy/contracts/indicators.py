from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import isfinite
from typing import Protocol

from money_maker.core.errors import InvalidValueError


@dataclass(frozen=True, slots=True)
class Reading:
    target: datetime
    available: datetime
    value: float | None
    reason: str | None
    observed: int
    expected: int
    revision: int

    @property
    def complete(self) -> bool:
        return self.observed == self.expected and self.value is not None


type History = Callable[[str, int], tuple[Reading, ...]]
type Catalog = Callable[[], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class Indicators:
    cutoff: datetime | None = None
    _read: History | None = field(default=None, repr=False, compare=False)
    _keys: Catalog | None = field(default=None, repr=False, compare=False)

    def keys(self) -> tuple[str, ...]:
        return self._keys() if self._keys else ()

    def history(self, key: str, count: int = 1) -> tuple[Reading, ...]:

        if not key or count < 1 or count > 100_000:
            raise InvalidValueError("invalid indicator key or history size")
        if self._read is None or self.cutoff is None:
            return ()
        rows = self._read(key, count)
        previous = None
        for row in rows:
            if (
                max(row.available, row.target) > self.cutoff
                or (previous and row.target <= previous)
                or (row.value is not None and not isfinite(row.value))
            ):
                raise InvalidValueError("invalid or future indicator observation")
            previous = row.target
        return rows

    def latest(
        self, key: str, *, max_age: timedelta | None = None, complete: bool = False
    ) -> Reading | None:
        rows = self.history(key)
        if not rows or self.cutoff is None:
            return None
        last = rows[-1]
        if (complete and not last.complete) or (
            max_age is not None and self.cutoff - last.target > max_age
        ):
            return None
        if complete and key.endswith("/relative_volume25"):
            baseline = self.latest(key.removesuffix("relative_volume25") + "baseline_days")
            if not baseline or baseline.target != last.target or baseline.value != 25:
                return None
        return last

    def value(
        self, key: str, *, max_age: timedelta | None = None, complete: bool = False
    ) -> float | None:
        row = self.latest(key, max_age=max_age, complete=complete)
        return row.value if row else None


class IndicatorSource(Protocol):
    def at(self, cutoff: datetime, /) -> Indicators: ...
