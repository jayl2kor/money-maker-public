from decimal import Decimal

from money_maker.core.errors import InvalidValueError


def bought_cost(
    held_cost: Decimal, amount: Decimal, fee: Decimal, tax: Decimal | None = None
) -> Decimal:

    cost = held_cost + amount + fee
    return cost + tax if tax else cost


def released_cost(held_quantity: Decimal, held_cost: Decimal, sold_quantity: Decimal) -> Decimal:

    if sold_quantity <= 0:
        msg = f"sold quantity must be positive, got {sold_quantity}"
        raise InvalidValueError(msg)
    if sold_quantity > held_quantity:
        msg = f"cannot sell {sold_quantity}: only {held_quantity} held"
        raise InvalidValueError(msg)
    return held_cost * sold_quantity / held_quantity
