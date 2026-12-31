from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final

from money_maker.core.errors import InvalidValueError
from money_maker.matching.books import Book, BookTransfer
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession
from money_maker.matching.snapshot import BookValues, with_transfers
from money_maker.strategy.contracts.fills import Fill
from money_maker.strategy.contracts.intents import BuyBudget, BuyQuantity, Intent, MarketPhase

SESSION_WINDOWS: Final[Mapping[MarketPhase, MarketSession]] = MappingProxyType(
    {
        "overnight": MarketSession.DAY,
        "premarket": MarketSession.PRE,
        "regular": MarketSession.REGULAR,
        "aftermarket": MarketSession.AFTER,
    }
)


@dataclass(frozen=True, slots=True)
class BookView:
    book: Book
    opening: BookValues
    closing: BookValues
    reinvest_unsettled: bool
    fills: tuple[Fill, ...]


def transferred(
    views: Sequence[BookView], transfers: Sequence[BookTransfer]
) -> tuple[BookView, ...]:

    if not transfers:
        return tuple(views)
    opening = with_transfers({v.book: v.opening for v in views}, transfers)
    closing = with_transfers({v.book: v.closing for v in views}, transfers)
    return tuple(replace(v, opening=opening[v.book], closing=closing[v.book]) for v in views)


@dataclass(frozen=True, slots=True)
class BookedIntent:
    book: Book
    intent: Intent
    session_window: MarketSession
    funding: tuple[FundingLot, ...] | None = None

    def __post_init__(self) -> None:
        if self.book is Book.CORE and self.session_window is not MarketSession.REGULAR:
            msg = f"a core intent is valid in the regular session only, got {self.session_window}"
            raise InvalidValueError(msg)
        if self.funding is not None and (
            self.book is not Book.SWING or not isinstance(self.intent, BuyBudget | BuyQuantity)
        ):
            msg = "funding lots belong to swing buy intents only"
            raise InvalidValueError(msg)
