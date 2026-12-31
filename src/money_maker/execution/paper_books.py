from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from money_maker.core.errors import InvalidValueError
from money_maker.execution.paper_account import PaperAccount, combine
from money_maker.matching.books import Book

_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class BookState:
    account: PaperAccount
    reinvest_unsettled: bool = False

    @property
    def buyable_cash(self) -> Decimal:
        return self.account.buyable_cash(reinvest_unsettled=self.reinvest_unsettled)


def _empty() -> BookState:
    return BookState(PaperAccount(cash=_ZERO))


@dataclass(frozen=True, slots=True)
class FillBooks:
    core: BookState
    swing: BookState = field(default_factory=_empty)

    def state(self, book: Book) -> BookState:
        return self.core if book is Book.CORE else self.swing

    def with_state(self, book: Book, state: BookState) -> "FillBooks":
        return replace(self, core=state) if book is Book.CORE else replace(self, swing=state)

    def with_account(self, book: Book, account: PaperAccount) -> "FillBooks":
        return self.with_state(book, replace(self.state(book), account=account))

    def with_reinvest(self, book: Book, *, flag: bool) -> "FillBooks":
        return self.with_state(book, replace(self.state(book), reinvest_unsettled=flag))

    def transfer(self, source: Book, target: Book, amount: Decimal) -> "FillBooks":

        if source is target or amount <= 0:
            msg = f"transfer needs two books and a positive amount, got {source}->{target} {amount}"
            raise InvalidValueError(msg)
        sender = self.state(source).account
        if amount > sender.cash:
            msg = f"transfer {amount} exceeds {source} settled cash {sender.cash}"
            raise InvalidValueError(msg)
        receiver = self.state(target).account
        moved = self.with_account(source, sender.with_cash(sender.cash - amount))
        return moved.with_account(target, receiver.with_cash(receiver.cash + amount))

    def settle(self, through: date) -> "FillBooks":
        return replace(
            self,
            core=replace(self.core, account=self.core.account.settle(through)),
            swing=replace(self.swing, account=self.swing.account.settle(through)),
        )

    def with_marks(self, closes: tuple[tuple[str, Decimal], ...]) -> "FillBooks":
        return replace(
            self,
            core=replace(self.core, account=self.core.account.with_marks(closes)),
            swing=replace(self.swing, account=self.swing.account.with_marks(closes)),
        )

    def combined(self) -> PaperAccount:

        return combine(self.core.account, self.swing.account)

    def buyable_cash(self) -> Decimal:

        return self.core.buyable_cash + self.swing.buyable_cash

    def equity(self) -> Decimal:
        return self.combined().equity()
