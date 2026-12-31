import os
import threading
import time
import uuid
from collections.abc import Callable

_MAX_TS = (1 << 48) - 1
_COUNTER_MAX = 0xFFF
_SEED_MASK = 0x7FF
_RAND_B_MASK = (1 << 62) - 1


def _system_time_ms() -> int:
    return time.time_ns() // 1_000_000


class UuidV7Generator:
    def __init__(
        self,
        time_ms: Callable[[], int] = _system_time_ms,
        random_bytes: Callable[[int], bytes] = os.urandom,
    ) -> None:
        self._time_ms = time_ms
        self._random_bytes = random_bytes
        self._lock = threading.Lock()
        self._last_ts = -1
        self._counter = 0

    def __call__(self) -> uuid.UUID:
        with self._lock:
            ts, counter = self._next_ts_counter()
            rand_b = int.from_bytes(self._random_bytes(8), "big") & _RAND_B_MASK
        value = (ts << 80) | (0x7 << 76) | (counter << 64) | (0b10 << 62) | rand_b
        return uuid.UUID(int=value)

    def _next_ts_counter(self) -> tuple[int, int]:
        now = self._time_ms()
        if now < 0 or now > _MAX_TS:
            msg = f"timestamp {now} ms is outside the 48-bit UUIDv7 range"
            raise ValueError(msg)
        if now > self._last_ts:
            self._last_ts = now
            self._counter = self._seed_counter()
        elif self._counter < _COUNTER_MAX:
            self._counter += 1
        else:
            if self._last_ts >= _MAX_TS:
                msg = "UUIDv7 timestamp overflow while borrowing for the counter"
                raise ValueError(msg)
            self._last_ts += 1
            self._counter = self._seed_counter()
        return self._last_ts, self._counter

    def _seed_counter(self) -> int:
        return int.from_bytes(self._random_bytes(2), "big") & _SEED_MASK


_default_generator = UuidV7Generator()


def new_id() -> uuid.UUID:

    return _default_generator()


def uuid7_timestamp_ms(value: uuid.UUID) -> int:

    if value.version != 7:
        msg = f"expected a version 7 UUID, got version {value.version}"
        raise ValueError(msg)
    return value.int >> 80
