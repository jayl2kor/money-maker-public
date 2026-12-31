import json
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime

from money_maker.core.errors import InvalidValueError
from money_maker.matching.books import BookDirectives

type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None


def render_json(value: JsonValue) -> str:

    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        msg = f"not a JSON value: {exc}"
        raise InvalidValueError(msg) from exc


def frozen_copy(value: JsonValue) -> JsonValue:

    copied: JsonValue = json.loads(render_json(value))
    return copied


def stored_rows(
    decision: "DecisionRecord", state: "StateRecord"
) -> tuple["DecisionRecord", "StateRecord"]:

    return (
        replace(
            decision,
            risk_result=frozen_copy(decision.risk_result),
            target_weights=frozen_copy(decision.target_weights),
            intents=frozen_copy(decision.intents),
            fill_context=frozen_copy(decision.fill_context),
        ),
        replace(state, content=frozen_copy(state.content)),
    )


_SHA256 = re.compile(r"[0-9a-f]{64}")


def _check_sha256(name: str, value: str | None) -> None:

    if value is not None and _SHA256.fullmatch(value) is None:
        msg = f"{name} must be 64 lowercase hex digits, got {value!r}"
        raise InvalidValueError(msg)


def transfer_event_id(decision_id: uuid.UUID, seq: int) -> uuid.UUID:

    return uuid.uuid5(decision_id, str(seq))


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    decision_id: uuid.UUID
    session_id: uuid.UUID
    bar_end: datetime
    input_watermark: int
    new_state_sha256: str
    risk_result: JsonValue
    duration_ms: int
    target_weights: JsonValue = field(default_factory=dict[str, JsonValue])
    intents: JsonValue = field(default_factory=list[JsonValue])
    directives: BookDirectives = field(default_factory=BookDirectives)
    fill_context: JsonValue = None
    bundle_sha256: str | None = None
    prev_state_sha256: str | None = None

    def __post_init__(self) -> None:
        for name in ("new_state_sha256", "bundle_sha256", "prev_state_sha256"):
            _check_sha256(name, getattr(self, name))
        if self.input_watermark < 0 or self.duration_ms < 0:
            msg = "input_watermark and duration_ms must be >= 0 (decisions CHECKs)"
            raise InvalidValueError(msg)


@dataclass(frozen=True, slots=True)
class StateRecord:
    release_id: str
    schema_id: str
    schema_version: int
    content: JsonValue
    sha256: str

    def __post_init__(self) -> None:
        _check_sha256("sha256", self.sha256)
        if self.schema_version < 1:
            msg = f"schema_version must be >= 1, got {self.schema_version}"
            raise InvalidValueError(msg)
