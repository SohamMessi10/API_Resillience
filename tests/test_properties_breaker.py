"""Property tests: the circuit breaker opens exactly when a reference model says it should."""

from hypothesis import given
from hypothesis import strategies as st

from resilab.breaker import CircuitBreaker
from resilab.clock import FakeClock


def state(breaker: CircuitBreaker) -> str:
    # Read through a function so mypy does not narrow the property between reads.
    return breaker.state


# Each step: idle for some time, then report one outcome (True = failure).
# Times, windows and thresholds come from small grids so that the boundary
# cases (a rate exactly at the threshold, an outcome exactly one window old)
# actually occur; with arbitrary floats they almost never do.
steps = st.lists(
    st.tuples(st.sampled_from([0.0, 0.5, 1.0, 2.0]), st.booleans()),
    max_size=60,
)


@given(
    steps,
    st.integers(min_value=1, max_value=8),
    st.sampled_from([0.25, 0.5, 2 / 3, 0.75, 1.0]),
    st.integers(min_value=1, max_value=12),
    st.sampled_from([0.5, 1.0, 2.0, 4.0]),
)
def test_breaker_opens_exactly_when_the_model_says(
    ops: list[tuple[float, bool]],
    threshold: int,
    rate_threshold: float,
    minimum_calls: int,
    window: float,
) -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(
        failure_threshold=threshold,
        recovery_timeout=1e9,  # once open, it stays open for the rest of the run
        clock=clock,
        failure_rate_threshold=rate_threshold,
        minimum_calls=minimum_calls,
        window=window,
    )
    history: list[tuple[float, bool]] = []
    consecutive = 0
    for idle, failed in ops:
        clock.advance(idle)
        if state(breaker) == "open":
            break
        now = clock.now()
        history.append((now, failed))
        consecutive = consecutive + 1 if failed else 0
        recent = [f for t, f in history if t > now - window]
        rate_trips = len(recent) >= minimum_calls and sum(recent) / len(recent) >= rate_threshold
        should_open = failed and (consecutive >= threshold or rate_trips)
        if failed:
            breaker.record_failure()
        else:
            breaker.record_success()
        assert (state(breaker) == "open") == should_open
