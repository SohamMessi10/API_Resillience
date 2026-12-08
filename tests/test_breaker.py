import pytest

from resilab.breaker import CircuitBreaker, HostCircuitBreakers
from resilab.clock import FakeClock


def state(breaker: CircuitBreaker) -> str:
    # The property changes as time passes; read it through a function so the
    # type checker does not narrow it to the value seen by a previous assert.
    return breaker.state


def make(threshold: int = 3, timeout: float = 5.0) -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    return CircuitBreaker(failure_threshold=threshold, recovery_timeout=timeout, clock=clock), clock


def test_starts_closed_and_allows() -> None:
    breaker, _ = make()
    assert state(breaker) == "closed"
    assert breaker.allow()


def test_opens_after_threshold_consecutive_failures() -> None:
    breaker, _ = make(threshold=3)
    for _ in range(2):
        breaker.record_failure()
    assert state(breaker) == "closed"
    breaker.record_failure()
    assert state(breaker) == "open"
    assert not breaker.allow()


def test_success_resets_the_failure_count() -> None:
    breaker, _ = make(threshold=3)
    breaker.record_failure()
    breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()
    breaker.record_failure()
    assert state(breaker) == "closed"
    assert breaker.consecutive_failures == 2


def test_open_turns_half_open_after_recovery_timeout() -> None:
    breaker, clock = make(threshold=1, timeout=5.0)
    breaker.record_failure()
    clock.advance(4.9)
    assert state(breaker) == "open"
    assert breaker.retry_in() == pytest.approx(0.1)
    clock.advance(0.1)
    assert state(breaker) == "half_open"
    assert breaker.retry_in() == 0.0


def test_half_open_allows_one_probe_at_a_time() -> None:
    breaker, clock = make(threshold=1)
    breaker.record_failure()
    clock.advance(5)
    assert breaker.allow()
    assert not breaker.allow()
    breaker.record_neutral()
    assert breaker.allow()


def test_successful_probe_closes() -> None:
    breaker, clock = make(threshold=1)
    breaker.record_failure()
    clock.advance(5)
    assert breaker.allow()
    breaker.record_success()
    assert state(breaker) == "closed"
    assert breaker.allow()
    assert breaker.allow()


def test_failed_probe_reopens_and_restarts_timer() -> None:
    breaker, clock = make(threshold=3, timeout=5.0)
    for _ in range(3):
        breaker.record_failure()
    clock.advance(5)
    assert breaker.allow()
    breaker.record_failure()  # one failure in half-open is enough
    assert state(breaker) == "open"
    clock.advance(4.9)
    assert not breaker.allow()
    clock.advance(0.1)
    assert breaker.allow()


def test_closed_has_no_retry_delay() -> None:
    breaker, _ = make()
    assert breaker.retry_in() == 0.0


@pytest.mark.parametrize(("threshold", "timeout"), [(0, 1.0), (1, 0.0), (1, -1.0)])
def test_invalid_config(threshold: int, timeout: float) -> None:
    with pytest.raises(ValueError):
        CircuitBreaker(failure_threshold=threshold, recovery_timeout=timeout)


def test_host_breakers_are_independent_and_reused() -> None:
    clock = FakeClock()
    registry = HostCircuitBreakers(failure_threshold=1, clock=clock)
    a = registry.for_host("a.example")
    a.record_failure()
    assert state(registry.for_host("a.example")) == "open"
    assert registry.for_host("A.EXAMPLE") is a  # host names are case-insensitive
    assert state(registry.for_host("b.example")) == "closed"
    assert registry.hosts() == ["a.example", "b.example"]


def test_host_breakers_evict_least_recently_used() -> None:
    registry = HostCircuitBreakers(max_hosts=2, clock=FakeClock())
    a = registry.for_host("a")
    registry.for_host("b")
    registry.for_host("a")  # a is now most recent
    registry.for_host("c")  # evicts b
    assert registry.hosts() == ["a", "c"]
    assert len(registry) == 2
    assert registry.for_host("a") is a


@pytest.mark.parametrize(
    "kwargs", [{"max_hosts": 0}, {"failure_threshold": 0}, {"recovery_timeout": 0}]
)
def test_host_breakers_validate_settings_up_front(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        HostCircuitBreakers(**kwargs)  # type: ignore[arg-type]
