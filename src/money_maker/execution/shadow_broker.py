from decimal import Decimal
from typing import Final

from money_maker.execution.broker import (
    Broker,
    BrokerOrder,
    OrderQuery,
    OrderRequest,
    PlaceOutcome,
    PlaceResult,
    Position,
)

SHADOW_CODE: Final = "shadow"


class ShadowBroker:
    __slots__ = ("_inner",)

    def __init__(self, inner: Broker) -> None:
        self._inner = inner

    async def place(self, request: OrderRequest) -> PlaceResult:
        return PlaceResult(PlaceOutcome.NOT_SENT, code=SHADOW_CODE)

    async def cancel(self, broker_order_id: str) -> PlaceResult:
        return PlaceResult(PlaceOutcome.NOT_SENT, code=SHADOW_CODE)

    async def get_order(self, broker_order_id: str) -> BrokerOrder:
        return await self._inner.get_order(broker_order_id)

    async def list_orders(self, query: OrderQuery) -> tuple[BrokerOrder, ...]:
        return await self._inner.list_orders(query)

    async def positions(self) -> tuple[Position, ...]:
        return await self._inner.positions()

    async def buying_power(self) -> Decimal:
        return await self._inner.buying_power()

    async def sellable(self, symbol: str) -> Decimal:
        return await self._inner.sellable(symbol)
