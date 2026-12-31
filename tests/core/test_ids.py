import threading
import uuid
from collections.abc import Callable, Iterator

import pytest

from money_maker.core.ids import UuidV7Generator, new_id, uuid7_timestamp_ms

T0 = 1_764_806_400_000


def _times(values: list[int]) -> Callable[[], int]:
    it: Iterator[int] = iter(values)
    return lambda: next(it)


def _zero_random(n: int) -> bytes:
    return bytes(n)


def test_version_and_variant_bits() -> None:
    value = new_id()
    assert value.version == 7
    assert value.variant == uuid.RFC_4122
    raw = value.int
    assert (raw >> 76) & 0xF == 7
    assert (raw >> 62) & 0b11 == 0b10


def test_timestamp_is_embedded_in_top_48_bits() -> None:
    gen = UuidV7Generator(time_ms=lambda: T0)
    assert uuid7_timestamp_ms(gen()) == T0


def test_uniqueness_over_many_ids() -> None:
    ids = [new_id() for _ in range(20_000)]
    assert len(set(ids)) == len(ids)


def test_ids_are_sorted_by_generation_order() -> None:
    ids = [new_id() for _ in range(5_000)]
    assert ids == sorted(ids)
    assert [i.bytes for i in ids] == sorted(i.bytes for i in ids)


def test_time_ordering_across_milliseconds() -> None:
    gen = UuidV7Generator(time_ms=_times([T0, T0 + 1, T0 + 50]))
    a, b, c = gen(), gen(), gen()
    assert a < b < c
    assert [uuid7_timestamp_ms(x) for x in (a, b, c)] == [T0, T0 + 1, T0 + 50]


def test_monotonic_within_same_millisecond_with_injected_time() -> None:
    gen = UuidV7Generator(time_ms=lambda: T0)
    ids = [gen() for _ in range(1_000)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_counter_increments_by_one_within_same_ms() -> None:
    gen = UuidV7Generator(time_ms=lambda: T0, random_bytes=_zero_random)
    a, b = gen(), gen()
    counter_a = (a.int >> 64) & 0xFFF
    counter_b = (b.int >> 64) & 0xFFF
    assert counter_b == counter_a + 1


def test_counter_overflow_borrows_next_millisecond() -> None:
    gen = UuidV7Generator(time_ms=lambda: T0, random_bytes=lambda n: b"\xff" * n)
    ids = [gen() for _ in range(5_000)]
    assert ids == sorted(ids)
    assert uuid7_timestamp_ms(ids[-1]) > T0


def test_clock_going_backwards_stays_monotonic() -> None:
    gen = UuidV7Generator(time_ms=_times([T0 + 10, T0, T0 + 5]))
    a, b, c = gen(), gen(), gen()
    assert a < b < c
    assert uuid7_timestamp_ms(b) == T0 + 10


def test_thread_safe_uniqueness() -> None:
    gen = UuidV7Generator()
    out: list[uuid.UUID] = []
    lock = threading.Lock()

    def work() -> None:
        local = [gen() for _ in range(2_000)]
        with lock:
            out.extend(local)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == 8_000


@pytest.mark.parametrize("bad", [-1, 1 << 48])
def test_rejects_out_of_range_timestamp(bad: int) -> None:
    gen = UuidV7Generator(time_ms=lambda: bad)
    with pytest.raises(ValueError, match="timestamp"):
        gen()


def test_timestamp_helper_rejects_non_v7() -> None:
    with pytest.raises(ValueError, match="version 7"):
        uuid7_timestamp_ms(uuid.uuid4())


def test_counter_borrow_past_max_timestamp_raises() -> None:
    max_ts = (1 << 48) - 1
    gen = UuidV7Generator(time_ms=lambda: max_ts, random_bytes=lambda n: b"\xff" * n)

    def exhaust() -> None:
        for _ in range(5_000):
            gen()

    with pytest.raises(ValueError, match="overflow"):
        exhaust()
