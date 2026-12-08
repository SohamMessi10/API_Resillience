import time

import pytest

from resilab.clock import Clock, FakeClock, RealClock


def test_fake_clock_starts_at_given_time() -> None:
    assert FakeClock().now() == 0.0
    assert FakeClock(start=12.5).now() == 12.5


async def test_fake_clock_sleep_advances_and_records() -> None:
    clock = FakeClock()
    await clock.sleep(1.5)
    await clock.sleep(0.25)
    assert clock.now() == pytest.approx(1.75)
    assert clock.sleeps == [1.5, 0.25]


async def test_fake_clock_negative_sleep_is_zero() -> None:
    clock = FakeClock(start=3.0)
    await clock.sleep(-2)
    assert clock.now() == 3.0
    assert clock.sleeps == [0.0]


async def test_fake_clock_sleep_does_not_block() -> None:
    clock = FakeClock()
    started = time.perf_counter()
    await clock.sleep(3600)
    assert time.perf_counter() - started < 0.5
    assert clock.now() == 3600


def test_fake_clock_advance_rejects_negative() -> None:
    clock = FakeClock()
    clock.advance(2)
    assert clock.now() == 2
    with pytest.raises(ValueError):
        clock.advance(-1)


async def test_real_clock_is_monotonic_and_sleeps() -> None:
    clock = RealClock()
    t0 = clock.now()
    await clock.sleep(0.01)
    assert clock.now() >= t0 + 0.005


def test_both_clocks_satisfy_protocol() -> None:
    assert isinstance(RealClock(), Clock)
    assert isinstance(FakeClock(), Clock)


async def test_real_clock_timeout_raises_on_expiry() -> None:
    clock = RealClock()
    with pytest.raises(TimeoutError):
        async with clock.timeout(0.01):
            await clock.sleep(1)


async def test_fake_clock_timeout_is_a_no_op() -> None:
    clock = FakeClock()
    async with clock.timeout(0.0):
        await clock.sleep(5)
    assert clock.now() == 5
