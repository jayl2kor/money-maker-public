from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from money_maker.matching.books import Book, BookDirectives
from money_maker.strategy.contracts.books import BookedIntent, BookView
from money_maker.strategy.contracts.bundle import Bundle
from money_maker.strategy.contracts.indicators import Indicators
from money_maker.strategy.contracts.market import Frame
from money_maker.strategy.contracts.observations import DailyLevels, MacroState


@dataclass(frozen=True, slots=True)
class FillContext:
    indicators: MacroState = field(default_factory=MacroState)
    daily: tuple[DailyLevels, ...] = ()


@dataclass(frozen=True, slots=True)
class MinuteInput:
    bundle: Bundle
    frame: Frame
    core: BookView
    swing: BookView
    fill_count: int
    data: Indicators = field(default_factory=Indicators)


@dataclass(frozen=True, slots=True)
class StateBytes:
    schema_id: str
    schema_version: int
    content: bytes


@dataclass(frozen=True, slots=True)
class MinuteOutput:
    intents: tuple[BookedIntent, ...]
    directives: BookDirectives
    fill_context: tuple[tuple[Book, FillContext], ...]
    state: StateBytes


class MinuteEvaluator(Protocol):
    def __call__(self, minute: MinuteInput, /) -> MinuteOutput: ...


class BundleSource(Protocol):
    def bundle(self, day: date, /) -> Bundle: ...


class FrameSource(Protocol):
    def frames(self, bundle: Bundle, /) -> tuple[Frame, ...]: ...
