"""Optional failure-rate rule: open on the share of failures in a sliding window."""

import pytest

from resilab.breaker import CircuitBreaker, HostCircuitBreakers
from resilab.clock import FakeClock


def state(breaker: CircuitBreaker) -> str:
    return breaker.state


def rate_breaker(clock: FakeClock, **kwargs: float) -> CircuitBreaker:
    settings: dict[str, float] = {
        "failure_threshold": 5,
        "failure_rate_threshold": 0.5,
        "minimum_calls": 10,
        "window": 10.0,
        **kwargs,
    }
    return CircuitBreaker(clock=clock, **settings)  # type: ignore[arg-type]


def test_intermittent_failures_never_trip_the_consecutive_count_alone() -> None:
    breaker = CircuitBreaker(failure_threshold=5, clock=FakeClock())
    for _ in range(20):  # 60% failures, never more than 2 in a row
        breaker.record_failure()
        breaker.record_failure()
        breaker.record_success()
    assert state(breaker) == "closed"


def test_failure_rate_opens_on_intermittent_failures() -> None:
    clock = FakeClock()
    breaker = rate_breaker(clock)
    outcomes = [True, True, False] * 3 + [True]  # 7 of 10 failed, at most 2 in a row
    for failed in outcomes[:-1]:
        breaker.record_failure() if failed else breaker.record_success()
        clock.advance(0.1)
    assert state(breaker) == "closed"  # only 9 calls so far: below minimum_calls
    breaker.record_failure()
    assert state(breaker) == "open"


def test_failure_rate_below_threshold_stays_closed() -> None:
    clock = FakeClock()
    breaker = rate_breaker(clock)
    for i in range(30):  # 1 in 3 failed
        breaker.record_failure() if i % 3 == 0 else breaker.record_success()
    assert state(breaker) == "closed"


def test_failure_rate_forgets_outcomes_older_than_the_window() -> None:
    clock = FakeClock()
    breaker = rate_breaker(clock, window=1.0)
    for _ in range(4):
        breaker.record_failure()
        breaker.record_success()
    clock.advance(1.5)  # those 8 calls leave the window
    for _ in range(5):
        breaker.record_success()
    breaker.record_failure()
    assert state(breaker) == "closed"  # 1 failure in 6 recent calls, under minimum anyway


def test_neutral_outcomes_do_not_count_toward_the_rate() -> None:
    clock = FakeClock()
    breaker = rate_breaker(clock)
    for _ in range(20):
        breaker.record_neutral()
    for _ in range(4):
        breaker.record_failure()
        breaker.record_success()
    assert state(breaker) == "closed"  # 8 health-bearing calls: below minimum_calls


def test_closing_after_a_probe_starts_a_fresh_window() -> None:
    clock = FakeClock()
    breaker = rate_breaker(clock, recovery_timeout=1.0)
    for _ in range(10):
        breaker.record_failure() if breaker.allow() else None
        breaker.record_success() if breaker.allow() else None
    assert state(breaker) == "open"
    clock.advance(1.0)
    assert breaker.allow()
    breaker.record_success()  # probe succeeds: closed, old outcomes forgotten
    assert state(breaker) == "closed"
    breaker.record_failure()
    assert state(breaker) == "closed"


def test_without_failure_rate_threshold_the_rule_is_off() -> None:
    breaker = CircuitBreaker(failure_threshold=50, clock=FakeClock())
    for _ in range(100):
        breaker.record_failure()
        breaker.record_success()
    assert state(breaker) == "closed"
    assert breaker.failure_rate_threshold is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"failure_rate_threshold": 0.0},
        {"failure_rate_threshold": 1.5},
        {"failure_rate_threshold": 0.5, "minimum_calls": 0},
        {"failure_rate_threshold": 0.5, "window": 0.0},
    ],
)
def test_invalid_failure_rate_settings(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        CircuitBreaker(**kwargs)  # type: ignore[arg-type]


def test_host_breakers_pass_the_failure_rate_rule_through() -> None:
    clock = FakeClock()
    registry = HostCircuitBreakers(
        failure_threshold=50, failure_rate_threshold=0.5, minimum_calls=4, clock=clock
    )
    breaker = registry.for_host("a.example")
    assert breaker.failure_rate_threshold == 0.5
    for _ in range(2):  # S F S F: the 4th outcome reaches minimum_calls at a 50% rate
        breaker.record_success()
        breaker.record_failure()
    assert state(breaker) == "open"
    with pytest.raises(ValueError):
        HostCircuitBreakers(failure_rate_threshold=2.0)
