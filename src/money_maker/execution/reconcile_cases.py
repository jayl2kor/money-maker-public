import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from money_maker.core.clock import ensure_utc
from money_maker.core.errors import MoneyMakerError
from money_maker.core.ids import new_id
from money_maker.execution.ledger_decisions import JsonValue, frozen_copy


class CaseResolution(StrEnum):
    FILL_CONFIRMED = "fill_confirmed"
    NOT_RECEIVED = "not_received"
    OPERATOR = "operator"


class CaseError(MoneyMakerError):
    pass


@dataclass(frozen=True, slots=True)
class ReconciliationCase:
    case_id: uuid.UUID
    order_id: uuid.UUID
    opened_at: datetime
    attempts: tuple[JsonValue, ...] = ()
    candidate_order_ids: tuple[str, ...] = ()
    resolution: CaseResolution | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    memo: str | None = None

    @property
    def is_open(self) -> bool:
        return self.resolution is None


@runtime_checkable
class CaseStore(Protocol):
    async def open_case(
        self,
        order_id: uuid.UUID,
        *,
        at: datetime,
        attempt: JsonValue,
        candidates: Sequence[str] = (),
    ) -> tuple[ReconciliationCase, bool]: ...

    async def open_case_of(self, order_id: uuid.UUID) -> ReconciliationCase | None: ...

    async def add_attempt(self, case_id: uuid.UUID, attempt: JsonValue) -> None: ...

    async def resolve(
        self,
        case_id: uuid.UUID,
        resolution: CaseResolution,
        *,
        by: str,
        at: datetime,
        memo: str | None = None,
    ) -> None: ...

    async def cases(self, order_id: uuid.UUID) -> tuple[ReconciliationCase, ...]: ...


class InMemoryCaseStore:
    def __init__(self) -> None:
        self._cases: dict[uuid.UUID, ReconciliationCase] = {}

    async def open_case(
        self,
        order_id: uuid.UUID,
        *,
        at: datetime,
        attempt: JsonValue,
        candidates: Sequence[str] = (),
    ) -> tuple[ReconciliationCase, bool]:
        found = await self.open_case_of(order_id)
        if found is not None:
            merged = replace(
                found,
                attempts=(*found.attempts, frozen_copy(attempt)),
                candidate_order_ids=tuple(candidates) or found.candidate_order_ids,
            )
            self._cases[found.case_id] = merged
            return merged, False
        created = ReconciliationCase(
            new_id(),
            order_id,
            ensure_utc(at),
            (frozen_copy(attempt),),
            tuple(candidates),
        )
        self._cases[created.case_id] = created
        return created, True

    async def open_case_of(self, order_id: uuid.UUID) -> ReconciliationCase | None:
        return next((c for c in self._cases.values() if c.order_id == order_id and c.is_open), None)

    async def add_attempt(self, case_id: uuid.UUID, attempt: JsonValue) -> None:
        found = self._open(case_id)
        self._cases[case_id] = replace(found, attempts=(*found.attempts, frozen_copy(attempt)))

    async def resolve(
        self,
        case_id: uuid.UUID,
        resolution: CaseResolution,
        *,
        by: str,
        at: datetime,
        memo: str | None = None,
    ) -> None:
        found = self._open(case_id)
        self._cases[case_id] = replace(
            found, resolution=resolution, resolved_by=by, resolved_at=ensure_utc(at), memo=memo
        )

    async def cases(self, order_id: uuid.UUID) -> tuple[ReconciliationCase, ...]:
        found = (c for c in self._cases.values() if c.order_id == order_id)
        return tuple(sorted(found, key=lambda c: (c.opened_at, c.case_id)))

    def _open(self, case_id: uuid.UUID) -> ReconciliationCase:
        found = self._cases.get(case_id)
        if found is None or not found.is_open:
            msg = f"case {case_id} is not open"
            raise CaseError(msg)
        return found
