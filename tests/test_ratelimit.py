import asyncio

import pytest

from resilab.clock import FakeClock
from resilab.ratelimit import TokenBucket


async def test_starts_full_and_burst_is_instant() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=2, capacity=5, clock=clock)
    for _ in range(5):
        assert await bucket.acquire() == 0.0
    assert clock.sleeps == []
    assert clock.now() == 0.0


async def test_next_acquire_after_burst_waits_one_over_rate() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=4, capacity=3, clock=clock)
    for _ in range(3):
        await bucket.acquire()
    waited = await bucket.acquire()
    assert waited == pytest.approx(0.25)
    assert clock.sleeps == [pytest.approx(0.25)]
    assert clock.now() == pytest.approx(0.25)


async def test_partial_refill_waits_only_for_the_deficit() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=10, capacity=1, clock=clock)
    await bucket.acquire()
    clock.advance(0.06)  # 0.6 tokens back
    assert await bucket.acquire() == pytest.approx(0.04)


async def test_refill_never_exceeds_capacity_after_long_idle() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=100, capacity=3, clock=clock)
    await bucket.acquire(3)
    clock.advance(10_000)
    assert bucket.tokens == 3
    for _ in range(3):
        assert await bucket.acquire() == 0.0
    assert await bucket.acquire() == pytest.approx(0.01)


@pytest.mark.parametrize(("rate", "capacity", "n"), [(10, 5, 50), (3, 1, 20), (100, 20, 300)])
async def test_concurrent_acquirers_never_oversubscribe(
    rate: float, capacity: float, n: int
) -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=rate, capacity=capacity, clock=clock)
    grant_times: list[float] = []

    async def worker() -> None:
        await bucket.acquire()
        grant_times.append(clock.now())

    await asyncio.gather(*(worker() for _ in range(n)))

    assert len(grant_times) == n
    # At every moment t, tokens granted so far <= capacity + rate * t.
    for i, t in enumerate(sorted(grant_times), start=1):
        assert i <= capacity + rate * t + 1e-9
    # And the limiter is not overly conservative: the last grant happens
    # exactly when the budget first allows n tokens.
    assert clock.now() == pytest.approx((n - capacity) / rate)


async def test_n_greater_than_capacity_raises() -> None:
    bucket = TokenBucket(rate=1, capacity=2, clock=FakeClock())
    with pytest.raises(ValueError):
        await bucket.acquire(3)
    with pytest.raises(ValueError):
        bucket.try_acquire(3)


@pytest.mark.parametrize("n", [0, -1])
async def test_non_positive_n_raises(n: float) -> None:
    with pytest.raises(ValueError):
        await TokenBucket(rate=1, capacity=2, clock=FakeClock()).acquire(n)


@pytest.mark.parametrize(("rate", "capacity"), [(0, 1), (-1, 1), (1, 0)])
def test_invalid_construction(rate: float, capacity: float) -> None:
    with pytest.raises(ValueError):
        TokenBucket(rate=rate, capacity=capacity, clock=FakeClock())


def test_try_acquire_never_waits() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=2, clock=clock)
    assert bucket.try_acquire()
    assert bucket.try_acquire()
    assert not bucket.try_acquire()
    clock.advance(1)
    assert bucket.try_acquire()


async def test_max_wait_exceeded_takes_nothing_and_does_not_sleep() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=1, clock=clock)
    await bucket.acquire()
    with pytest.raises(TimeoutError):
        await bucket.acquire(max_wait=0.5)
    assert clock.sleeps == []
    assert bucket.wait_time() == pytest.approx(1.0)
    assert await bucket.acquire(max_wait=1.5) == pytest.approx(1.0)


async def test_max_wait_equal_to_required_wait_is_refused() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=1, clock=clock)
    await bucket.acquire()
    with pytest.raises(TimeoutError):
        await bucket.acquire(max_wait=1.0)
    assert clock.sleeps == []


async def test_max_wait_zero_is_fine_when_no_wait_is_needed() -> None:
    bucket = TokenBucket(rate=1, capacity=1, clock=FakeClock())
    assert await bucket.acquire(max_wait=0.0) == 0.0


# FakeClock advances time inside sleep() before yielding, so a second acquire
# task would only start after the first one's sleep has already moved the
# clock. To model a caller queued behind a lock holder, these tests hold the
# bucket's lock themselves and move the clock while the caller waits on it.


async def test_max_wait_counts_time_spent_queued_behind_other_acquirers() -> None:
    # Found by the open-loop experiment: max_wait used to be compared only
    # after the lock was taken, so a caller could spend its whole max_wait in
    # the queue and then sleep the refill on top.
    clock = FakeClock()
    bucket = TokenBucket(rate=0.5, capacity=1, clock=clock)
    await bucket.acquire()  # empty: next token at t=2
    await bucket._lock.acquire()
    queued = asyncio.create_task(bucket.acquire(max_wait=1.5))
    await asyncio.sleep(0)  # queued has started waiting for the lock at t=0
    clock.advance(1.0)
    bucket._lock.release()
    with pytest.raises(TimeoutError):
        await queued  # 0.5 s of its budget is left; it still needs 1 s of refill
    assert clock.sleeps == []
    assert bucket.wait_time() == pytest.approx(1.0)  # took nothing


async def test_returned_wait_includes_time_queued_for_the_lock() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=1, clock=clock)
    await bucket.acquire()
    await bucket._lock.acquire()
    queued = asyncio.create_task(bucket.acquire(max_wait=1.5))
    await asyncio.sleep(0)
    clock.advance(1.0)
    bucket._lock.release()
    assert await queued == pytest.approx(1.0)  # all of it queued, no refill sleep
    assert clock.sleeps == []
