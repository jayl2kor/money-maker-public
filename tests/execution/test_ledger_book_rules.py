import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.core.ids import new_id
from money_maker.execution.ledger import (
    USD,
    USD_UNSETTLED,
    EntryKind,
    FillRecord,
    FillSource,
    LedgerEntry,
    LedgerRuleError,
    NewOrder,
    OrderKind,
    OrderRecord,
    OrderState,
)
from money_maker.execution.ledger_rules import (
    BookPosition,
    LedgerLine,
    LotBalance,
    balance_after,
    book_transfer_lines,
    check_fill_order,
    fill_lines,
    open_lots,
    settlement_lines,
    transfer_lines,
    validate_new_order,
)
from money_maker.matching.books import Book, BookTransfer
from money_maker.matching.cost_basis import bought_cost
from money_maker.matching.funding import FundingLot
from money_maker.matching.market import MarketSession, Side

D = Decimal
T0 = datetime(2026, 12, 3, 15, 30, tzinfo=UTC)
LOT_A, LOT_B = uuid.UUID(int=1), uuid.UUID(int=2)


def record(side: Side, book: Book = Book.SWING) -> OrderRecord:
    return OrderRecord(
        order_id=new_id(),
        session_id=new_id(),
        client_order_id="c",
        kind=OrderKind.CREATE,
        target_order_id=None,
        symbol="SOXL",
        side=side,
        quantity=D(20),
        limit_price=D(11),
        session_window=MarketSession.REGULAR,
        state=OrderState.ACCEPTED,
        broker_order_id="b",
        intended_at=T0,
        sending_at=T0,
        expires_at=None,
        decision_id=None,
        book=book,
    )


def fill(amount: str, fee: str, tax: str = "0", quantity: str = "17") -> FillRecord:
    return FillRecord(
        new_id(),
        new_id(),
        "k",
        D(quantity),
        D(amount),
        D(10),
        D(fee),
        D(tax),
        T0,
        FillSource.BROKER,
    )


def shape(lines: tuple[LedgerLine, ...]) -> list[tuple[object, ...]]:
    return [(x.book, x.asset, x.quantity_delta, x.kind, x.lot_fill_id) for x in lines]


def test_reinvest_buy_spends_usd_then_lots_on_the_total() -> None:

    position = BookPosition(
        D(100), (LotBalance(LOT_A, D(80)), LotBalance(LOT_B, D(50))), D(0), D(0)
    )
    lines = fill_lines(record(Side.BUY), fill("170", "0.17", "0.03"), position)
    s, u = Book.SWING, USD_UNSETTLED
    assert shape(lines) == [
        (s, USD, D(-100), EntryKind.FILL_BUY, None),
        (s, u, D("-70.20"), EntryKind.FILL_BUY, LOT_A),
        (s, "SOXL", D(17), EntryKind.FILL_BUY, None),
    ]
    assert lines[-1].cost_delta == D("170.20")
    assert lines[-1].cost_after == bought_cost(D(0), D(170), D("0.17"), D("0.03"))


def test_reinvest_buy_crosses_lots_with_the_total() -> None:
    position = BookPosition(D(0), (LotBalance(LOT_A, D(5)), LotBalance(LOT_B, D(50))), D(0), D(0))
    lines = fill_lines(record(Side.BUY), fill("8", "1"), position)
    assert [(x.asset, x.quantity_delta, x.kind, x.lot_fill_id) for x in lines[:2]] == [
        (USD_UNSETTLED, D(-5), EntryKind.FILL_BUY, LOT_A),
        (USD_UNSETTLED, D(-4), EntryKind.FILL_BUY, LOT_B),
    ]
    assert lines[2].asset == "SOXL"


def test_a_buy_rounds_the_cash_once_like_the_broker() -> None:

    amount, fee = D("117.9982365616962871995190584"), D("0.1179982365616962871995190584")
    position = BookPosition(D("10000.00"), (), D(0), D(0))
    lines = fill_lines(record(Side.BUY, Book.CORE), fill(str(amount), str(fee)), position)
    cash = position.cash + lines[0].quantity_delta
    assert str(cash) == str(position.cash - (amount + fee)) == "9881.883765201742016513281422"
    assert str(position.cash - amount - fee) == "9881.883765201742016513281423"


def test_a_buy_that_draws_on_a_lot_leaves_the_cash_at_the_brokers_zero() -> None:
    cash = D("1.000000000000000000000000")
    position = BookPosition(cash, (LotBalance(LOT_A, D(50)),), D(0), D(0))
    lines = fill_lines(record(Side.BUY), fill("8", "0.008"), position)
    assert str(cash + lines[0].quantity_delta) == str(cash - min(cash, D("8.008"))) == "0E-24"
    assert lines[1].quantity_delta == D("-7.008")


def test_buy_beyond_book_cash_and_lots_is_refused() -> None:
    position = BookPosition(D(10), (LotBalance(LOT_A, D(5)),), D(0), D(0))
    with pytest.raises(LedgerRuleError, match="book"):
        fill_lines(record(Side.BUY), fill("15", "0.01"), position)


def test_cash_buy_books_usd_only() -> None:
    position = BookPosition(D(500), (LotBalance(LOT_A, D(5)),), D(3), D("30.3"))
    lines = fill_lines(record(Side.BUY, Book.CORE), fill("170", "0.17"), position)
    assert [(x.asset, x.quantity_delta, x.kind) for x in lines] == [
        (USD, D("-170.17"), EntryKind.FILL_BUY),
        ("SOXL", D(17), EntryKind.FILL_BUY),
    ]
    assert {x.book for x in lines} == {Book.CORE}
    assert lines[-1].cost_after == (D("30.3") + D(170)) + D("0.17")


def test_sell_makes_a_lot_named_by_the_fill() -> None:
    sale = fill("120", "0.12", "0.03", quantity="10")
    lines = fill_lines(record(Side.SELL), sale, BookPosition(D(0), (), D(40), D(400)))
    assert shape(lines) == [
        (Book.SWING, "SOXL", D(-10), EntryKind.FILL_SELL, None),
        (Book.SWING, USD_UNSETTLED, D(120), EntryKind.FILL_SELL, sale.fill_id),
        (Book.SWING, USD_UNSETTLED, D("-0.12"), EntryKind.FEE, sale.fill_id),
        (Book.SWING, USD_UNSETTLED, D("-0.03"), EntryKind.TAX, sale.fill_id),
    ]
    assert (lines[0].cost_delta, lines[0].cost_after) == (D(-100), D(300))


def test_settlement_lines_are_per_lot() -> None:
    lines = settlement_lines(Book.CORE, (LotBalance(LOT_A, D(10)), LotBalance(LOT_B, D(4))))
    assert shape(lines) == [
        (Book.CORE, USD_UNSETTLED, D(-10), EntryKind.SETTLEMENT, LOT_A),
        (Book.CORE, USD, D(10), EntryKind.SETTLEMENT, LOT_A),
        (Book.CORE, USD_UNSETTLED, D(-4), EntryKind.SETTLEMENT, LOT_B),
        (Book.CORE, USD, D(4), EntryKind.SETTLEMENT, LOT_B),
    ]
    with pytest.raises(InvalidValueError):
        settlement_lines(Book.CORE, ())
    with pytest.raises(LedgerRuleError):
        settlement_lines(Book.CORE, (LotBalance(LOT_A, D(0)),))


def test_book_transfer_lines() -> None:
    decision = new_id()
    lines = book_transfer_lines(BookTransfer(Book.SWING, Book.CORE, D(7)), D(7), decision)
    assert [(x.book, x.asset, x.quantity_delta, x.kind) for x in lines] == [
        (Book.SWING, USD, D(-7), EntryKind.BOOK_TRANSFER),
        (Book.CORE, USD, D(7), EntryKind.BOOK_TRANSFER),
    ]
    assert {x.decision_id for x in lines} == {decision}
    with pytest.raises(LedgerRuleError, match="settled"):
        book_transfer_lines(BookTransfer(Book.SWING, Book.CORE, D(7)), D("6.99"), decision)


def test_transfer_in_is_settled_cash_or_shares() -> None:
    with pytest.raises(InvalidValueError):
        transfer_lines(Book.CORE, USD_UNSETTLED, D(1), None, D(0))
    (line,) = transfer_lines(Book.SWING, "SOXL", D(2), D(20), D("5.5"))
    assert (line.book, line.cost_delta, line.cost_after) == (Book.SWING, D(20), D("25.5"))


def test_balance_after_keeps_the_given_cost() -> None:
    given = D("1.123456789012345678901234569")
    line = LedgerLine(Book.CORE, "SOXL", D(1), D(1), EntryKind.FILL_BUY, cost_after=given)
    assert balance_after(D(0), D("0.1234567890123456789012345675"), line) == (D(1), given)
    plain = LedgerLine(Book.CORE, "SOXL", D(1), D(2), EntryKind.ADJUSTMENT)
    assert balance_after(D(1), D(3), plain) == (D(2), D(5))


def new_order(**changes: object) -> NewOrder:
    base: dict[str, object] = {
        "order_id": new_id(),
        "session_id": new_id(),
        "client_order_id": "c1",
        "symbol": "SOXL",
        "side": Side.BUY,
        "quantity": D(1),
        "limit_price": D(10),
        "session_window": MarketSession.REGULAR,
        "intended_at": T0,
        "book": Book.SWING,
    }
    return NewOrder(**{**base, **changes})  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "changes",
    [
        {"funding": (FundingLot(D(1), D(1)),), "side": Side.SELL},
        {"min_notional": D(20), "side": Side.SELL},
        {"min_price": D(1)},
        {"min_notional": D(-1)},
        {"level": 3, "levels": 2},
        {"level": 0},
        {"intent_seq": 0},
    ],
)
def test_order_terms_are_validated(changes: dict[str, object]) -> None:
    with pytest.raises(InvalidValueError):
        validate_new_order(new_order(**changes))


def test_valid_order_terms() -> None:
    validate_new_order(
        new_order(tag="t", level=1, levels=3, intent_seq=2, funding=(), min_notional=D(20))
    )


def test_settle_date_only_on_sells() -> None:
    dated = FillRecord(
        new_id(),
        new_id(),
        "k",
        D(1),
        D(1),
        D(1),
        D(0),
        D(0),
        T0,
        FillSource.BROKER,
        settle_date=date(2026, 12, 4),
    )
    check_fill_order(record(Side.SELL), dated)
    with pytest.raises(InvalidValueError):
        check_fill_order(record(Side.BUY), dated)
    check_fill_order(record(Side.BUY), replace(dated, settle_date=None))
    with pytest.raises(InvalidValueError, match="settlement date"):
        check_fill_order(record(Side.SELL), replace(dated, settle_date=None))


def entry(seq: int, book: Book, asset: str, delta: str, lot: uuid.UUID | None) -> LedgerEntry:
    return LedgerEntry(
        new_id(),
        seq,
        asset,
        D(delta),
        None,
        EntryKind.FILL_SELL,
        None,
        new_id(),
        None,
        T0,
        book=book,
        lot_fill_id=lot,
    )


def test_open_lots_are_in_list_order_without_spent_ones() -> None:
    entries = (
        entry(1, Book.CORE, USD_UNSETTLED, "5", LOT_B),
        entry(2, Book.CORE, USD_UNSETTLED, "9", LOT_A),
        entry(3, Book.SWING, USD_UNSETTLED, "4", uuid.UUID(int=3)),
        entry(4, Book.CORE, USD_UNSETTLED, "-5", LOT_B),
        entry(5, Book.CORE, USD_UNSETTLED, "-1", LOT_A),
    )
    assert open_lots(entries, Book.CORE) == (LotBalance(LOT_A, D(8)),)
