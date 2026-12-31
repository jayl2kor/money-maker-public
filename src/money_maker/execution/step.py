import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol, cast

from money_maker.core.clock import ensure_utc
from money_maker.core.errors import InvalidValueError
from money_maker.execution.ledger import BookLedger, FillRecord, Ledger, OrderRecord
from money_maker.execution.ledger_decisions import DecisionRecord, JsonValue, StateRecord
from money_maker.execution.paper_account import Holding, PaperAccount
from money_maker.execution.paper_books import BookState, FillBooks
from money_maker.execution.risk import OrderIntent, RiskVerdict
from money_maker.execution.risk_gate import RiskGate
from money_maker.matching.books import Book, BookDirectives
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import BarFrame, MarketSession, Side
from money_maker.matching.snapshot import BookValues, HoldingValue, LotValue, with_transfers
from money_maker.matching.unsettled import UnsettledLot


class FillStage(Protocol):
    async def __call__(self, frame: BarFrame, books: FillBooks, /) -> None: ...


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    book: Book
    opening: BookValues
    closing: BookValues
    reinvest_unsettled: bool
    fills: tuple[FillRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class StepSnapshot:
    frame: BarFrame
    books: tuple[BookSnapshot, ...]
    pending: tuple[OrderRecord, ...] = ()

    def book(self, book: Book) -> BookSnapshot:
        return next(b for b in self.books if b.book is book)


@dataclass(frozen=True, slots=True)
class Evaluation:
    intents: tuple[OrderIntent, ...]
    directives: BookDirectives
    state: StateRecord
    fill_context: JsonValue = None
    target_weights: JsonValue = field(default_factory=dict[str, JsonValue])


class Evaluator(Protocol):
    def __call__(self, snapshot: StepSnapshot, /) -> Evaluation: ...


@dataclass(frozen=True, slots=True)
class StepResult:
    snapshot: StepSnapshot
    decision: DecisionRecord
    intents: tuple[OrderIntent, ...]
    verdicts: tuple[RiskVerdict, ...]
    through_seq: int


def book_values(ledger: BookLedger) -> BookValues:
    return BookValues(
        cash=ledger.cash,
        lots=tuple(
            LotValue(str(lot.lot_fill_id), lot.settle_date, lot.amount) for lot in ledger.lots
        ),
        holdings=tuple(HoldingValue(h.asset, h.quantity, h.cost_basis) for h in ledger.holdings),
    )


def fill_books(books: Mapping[Book, BookLedger]) -> FillBooks:

    def state(book: Book) -> BookState:
        found = books.get(book)
        if found is None:
            return BookState(PaperAccount(cash=Decimal(0)))
        account = PaperAccount(
            cash=found.cash,
            unsettled=tuple(
                UnsettledLot(str(lot.lot_fill_id), lot.settle_date, lot.amount)
                for lot in found.lots
            ),
            holdings=tuple(
                Holding(h.asset, h.quantity, h.cost_basis) for h in found.holdings if h.quantity
            ),
        )
        return BookState(account, reinvest_unsettled=found.reinvest_unsettled)

    return FillBooks(core=state(Book.CORE), swing=state(Book.SWING))


def flags_in_force(snapshot: StepSnapshot, directives: BookDirectives) -> dict[Book, bool]:

    flags: dict[Book, bool] = {}
    for book in snapshot.books:
        flag = directives.flag(book.book)
        flags[book.book] = book.reinvest_unsettled if flag is None else flag
    return flags


def _intent_json(intent: OrderIntent) -> JsonValue:
    def text(value: Decimal | None) -> str | None:
        return None if value is None else str(value)

    return {
        "book": intent.book.value,
        "symbol": intent.symbol,
        "side": intent.side.value,
        "quantity": intent.quantity,
        "limit_price": text(intent.limit_price),
        "stop_price": text(intent.stop_price),
        "session_window": intent.session_window.value,
        "tag": intent.tag,
        "level": intent.level,
        "levels": intent.levels,
        "intent_seq": intent.intent_seq,
        "funding": None
        if intent.funding is None
        else [{"quantity": str(f.quantity), "cash": str(f.cash)} for f in intent.funding],
        "min_notional": text(intent.min_notional),
        "min_price": text(intent.min_price),
    }


def intent_from_json(value: JsonValue) -> OrderIntent:

    if not isinstance(value, dict):
        msg = f"a stored intent is an object, got {type(value).__name__}"
        raise InvalidValueError(msg)

    def dec(name: str) -> Decimal | None:
        found = value[name]
        return None if found is None else Decimal(str(found))

    def num(name: str) -> int | None:
        found = value[name]
        return None if found is None else int(str(found))

    funding = value["funding"]
    return OrderIntent(
        book=Book(str(value["book"])),
        symbol=str(value["symbol"]),
        side=Side(str(value["side"])),
        quantity=int(str(value["quantity"])),
        limit_price=dec("limit_price"),
        session_window=MarketSession(str(value["session_window"])),
        stop_price=dec("stop_price"),
        tag=None if value["tag"] is None else str(value["tag"]),
        level=num("level"),
        levels=num("levels"),
        intent_seq=num("intent_seq"),
        funding=None
        if funding is None
        else tuple(
            FundingLot(Decimal(str(f["quantity"])), Decimal(str(f["cash"])))
            for f in cast("list[dict[str, JsonValue]]", funding)
        ),
        min_notional=dec("min_notional"),
        min_price=dec("min_price"),
    )


def _risk_json(intents: tuple[OrderIntent, ...], verdicts: tuple[RiskVerdict, ...]) -> JsonValue:
    return [
        {
            "intent": seq,
            "book": intent.book.value,
            "passed": verdict.passed,
            "reason": verdict.reason.value if verdict.reason is not None else None,
        }
        for seq, (intent, verdict) in enumerate(zip(intents, verdicts, strict=True), start=1)
    ]


def _elapsed_ms() -> int:
    return time.monotonic_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class Step:
    ledger: Ledger
    session_id: uuid.UUID
    fills: FillStage
    evaluate: Evaluator
    risk: RiskGate
    clock_ms: Callable[[], int] = _elapsed_ms

    async def run(self, frame: BarFrame, *, input_watermark: int) -> StepResult:
        await self._settle(frame)
        opening = await self._books()
        await self.fills(frame, fill_books(opening))
        snapshot = await self._snapshot(frame, opening, await self._books())
        started = self.clock_ms()
        evaluation = self.evaluate(snapshot)
        closing = {b.book: b.closing for b in snapshot.books}
        after = with_transfers(closing, evaluation.directives.transfers)
        flags = flags_in_force(snapshot, evaluation.directives)
        verdicts = self.risk(frame, evaluation.intents, after, flags, snapshot.pending)
        decision = await self._decision(frame, evaluation, verdicts, input_watermark, started)
        await self.ledger.record_decision(decision, evaluation.state)
        through = await self.ledger.last_seq(self.session_id)
        return StepResult(snapshot, decision, evaluation.intents, verdicts, through)

    async def _settle(self, frame: BarFrame) -> None:
        if frame.session is not MarketSession.REGULAR:
            return
        for ledger in await self.ledger.book_ledgers(self.session_id):
            due = tuple(
                lot.lot_fill_id for lot in ledger.lots if lot.settle_date <= frame.trading_day
            )
            if due:
                name = f"settle:{ledger.book.value}:{frame.trading_day.isoformat()}"
                await self.ledger.record_settlement(
                    self.session_id,
                    book=ledger.book,
                    lots=due,
                    event_id=uuid.uuid5(self.session_id, name),
                    at=frame.bar_start,
                )

    async def _books(self) -> dict[Book, BookLedger]:
        return {b.book: b for b in await self.ledger.book_ledgers(self.session_id)}

    async def _snapshot(
        self,
        frame: BarFrame,
        opening: Mapping[Book, BookLedger],
        closing: Mapping[Book, BookLedger],
    ) -> StepSnapshot:
        last = await self.ledger.last_decision(self.session_id)
        since = last.bar_end if last is not None else None
        fills: dict[Book, list[FillRecord]] = {book: [] for book in Book}
        for fill in await self.ledger.fills_after(self.session_id, since):
            fills[(await self.ledger.get_order(fill.order_id)).book].append(fill)
        books = tuple(
            BookSnapshot(
                book,
                book_values(opening[book]),
                book_values(closing[book]),
                closing[book].reinvest_unsettled,
                tuple(fills[book]),
            )
            for book in Book
        )
        return StepSnapshot(frame, books, await self.ledger.open_orders(self.session_id))

    async def _decision(
        self,
        frame: BarFrame,
        evaluation: Evaluation,
        verdicts: tuple[RiskVerdict, ...],
        input_watermark: int,
        started: int,
    ) -> DecisionRecord:
        previous = await self.ledger.latest_state(self.session_id)
        bar_end = ensure_utc(frame.bar_end)
        return DecisionRecord(
            decision_id=uuid.uuid5(self.session_id, bar_end.isoformat()),
            session_id=self.session_id,
            bar_end=bar_end,
            input_watermark=input_watermark,
            new_state_sha256=evaluation.state.sha256,
            risk_result=_risk_json(evaluation.intents, verdicts),
            duration_ms=max(self.clock_ms() - started, 0),
            target_weights=evaluation.target_weights,
            intents=[_intent_json(intent) for intent in evaluation.intents],
            directives=evaluation.directives,
            fill_context=evaluation.fill_context,
            prev_state_sha256=previous.sha256 if previous is not None else None,
        )
