from decimal import Decimal

import pytest

from money_maker.core.errors import InvalidValueError
from money_maker.core.numbers import (
    Shares,
    format_decimal,
    parse_amount,
    parse_price,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0", Decimal(0)),
        ("12.3400", Decimal("12.3400")),
        ("-5.5", Decimal("-5.5")),
        (7, Decimal(7)),
        (Decimal("1E+3"), Decimal("1E+3")),
        ("0.000000001", Decimal("0.000000001")),
        (
            "123456789012345678901234567890.123456789",
            Decimal("123456789012345678901234567890.123456789"),
        ),
    ],
)
def test_parse_amount_accepts_str_int_decimal(raw: str | int | Decimal, expected: Decimal) -> None:
    result = parse_amount(raw)
    assert result == expected
    assert isinstance(result, Decimal)


def test_parse_amount_preserves_digits() -> None:
    assert str(parse_amount("12.3400")) == "12.3400"


@pytest.mark.parametrize("raw", [1.5, 0.1, float("nan")])
def test_parse_amount_rejects_float(raw: float) -> None:
    with pytest.raises(InvalidValueError, match="float"):
        parse_amount(raw)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("raw", [True, False, None, [1], b"1"])
def test_parse_amount_rejects_other_types(raw: object) -> None:
    with pytest.raises(InvalidValueError):
        parse_amount(raw)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "abc",
        " 1",
        "1 ",
        "1,000",
        "NaN",
        "Infinity",
        "-inf",
        "sNaN",
        "1e100",
        "1e9999999999",
        "1" * 65,
    ],
)
def test_parse_amount_rejects_bad_strings(raw: str) -> None:
    with pytest.raises(InvalidValueError):
        parse_amount(raw)


@pytest.mark.parametrize("raw", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_parse_amount_rejects_non_finite_decimal(raw: Decimal) -> None:
    with pytest.raises(InvalidValueError, match="finite"):
        parse_amount(raw)


def test_error_message_names_field() -> None:
    with pytest.raises(InvalidValueError, match="cash"):
        parse_amount(1.0, field="cash")  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("raw", ["0.0001", "45.67", 100, Decimal("1.230")])
def test_parse_price_accepts_positive(raw: str | int | Decimal) -> None:
    assert parse_price(raw) > 0


@pytest.mark.parametrize("raw", ["0", "-1", 0, Decimal("-0.01"), "-0"])
def test_parse_price_rejects_non_positive(raw: str | int | Decimal) -> None:
    with pytest.raises(InvalidValueError, match="positive"):
        parse_price(raw)


def test_parse_price_rejects_float() -> None:
    with pytest.raises(InvalidValueError, match="float"):
        parse_price(12.5)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("12.3400"), "12.3400"),
        (Decimal("1E+3"), "1000"),
        (Decimal("1.5E+2"), "150"),
        (Decimal("1E-7"), "0.0000001"),
        (Decimal("-0"), "0"),
        (Decimal("-0.000"), "0.000"),
        (Decimal("-12.5"), "-12.5"),
        (Decimal(0), "0"),
        (Decimal("123456789012345678901234567890.5"), "123456789012345678901234567890.5"),
    ],
)
def test_format_decimal_canonical(value: Decimal, expected: str) -> None:
    assert format_decimal(value) == expected


@pytest.mark.parametrize(
    "text",
    [
        "0",
        "1",
        "-1",
        "0.1",
        "12.3400",
        "1E-12",
        "9.99E+20",
        "-3.14159265358979323846264338327950288",
    ],
)
def test_format_round_trip_is_lossless(text: str) -> None:
    value = Decimal(text)
    out = format_decimal(value)
    assert Decimal(out) == value
    assert "E" not in out
    assert "e" not in out
    assert parse_amount(out) == value


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity")])
def test_format_decimal_rejects_non_finite(value: Decimal) -> None:
    with pytest.raises(InvalidValueError):
        format_decimal(value)


def test_format_decimal_rejects_non_decimal() -> None:
    with pytest.raises(InvalidValueError):
        format_decimal(1.5)  # pyright: ignore[reportArgumentType]


def test_shares_holds_whole_number() -> None:
    assert Shares(10).value == 10
    assert Shares(0).value == 0


@pytest.mark.parametrize("bad", [-1, -100])
def test_shares_rejects_negative(bad: int) -> None:
    with pytest.raises(InvalidValueError, match="non-negative"):
        Shares(bad)


@pytest.mark.parametrize("bad", [1.0, True, "3", Decimal(3)])
def test_shares_constructor_requires_int(bad: object) -> None:
    with pytest.raises(InvalidValueError):
        Shares(bad)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("5", 5), (7, 7), (Decimal("3.000"), 3), ("1E+2", 100), ("0", 0), ("-0", 0)],
)
def test_shares_parse_accepts_integral(raw: str | int | Decimal, expected: int) -> None:
    assert Shares.parse(raw) == Shares(expected)


@pytest.mark.parametrize("raw", ["1.5", Decimal("0.000001"), "-2", "abc"])
def test_shares_parse_rejects_fractional_negative_or_bad(raw: str | Decimal) -> None:
    with pytest.raises(InvalidValueError):
        Shares.parse(raw)


def test_shares_parse_rejects_float() -> None:
    with pytest.raises(InvalidValueError, match="float"):
        Shares.parse(2.0)  # pyright: ignore[reportArgumentType]


def test_shares_is_immutable_and_ordered() -> None:
    s = Shares(3)
    with pytest.raises(AttributeError):
        s.value = 4  # pyright: ignore[reportAttributeAccessIssue]
    assert Shares(2) < Shares(3)
    assert hash(Shares(3)) == hash(Shares(3))


def test_shares_to_decimal() -> None:
    assert Shares(4).to_decimal() == Decimal(4)
