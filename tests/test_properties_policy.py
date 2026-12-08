"""Property-based tests for RetryPolicy backoff."""

import random

from hypothesis import given
from hypothesis import strategies as st

from resilab.policy import RetryPolicy

delays = st.floats(min_value=0.0, max_value=100.0, allow_nan=False)
multipliers = st.floats(min_value=1.0, max_value=10.0, allow_nan=False)
attempts = st.integers(min_value=1, max_value=10_000)
jitters = st.sampled_from(["full", "equal", "none"])


@given(delays, delays, multipliers, attempts, jitters, st.integers())
def test_backoff_within_zero_and_cap(
    base: float, max_delay: float, mult: float, attempt: int, jitter: str, seed: int
) -> None:
    p = RetryPolicy(
        base_delay=base,
        max_delay=max_delay,
        multiplier=mult,
        jitter=jitter,  # type: ignore[arg-type]
        rng=random.Random(seed),
    )
    cap = p.backoff_cap(attempt)
    assert 0.0 <= cap <= max_delay
    assert 0.0 <= p.backoff(attempt) <= cap


@given(delays, delays, multipliers, st.integers(min_value=1, max_value=500))
def test_cap_is_monotonic_in_attempt(base: float, max_delay: float, mult: float, n: int) -> None:
    p = RetryPolicy(base_delay=base, max_delay=max_delay, multiplier=mult, jitter="none")
    assert p.backoff_cap(n) <= p.backoff_cap(n + 1)


@given(delays, delays, attempts)
def test_equal_jitter_keeps_half_the_cap(base: float, max_delay: float, attempt: int) -> None:
    p = RetryPolicy(base_delay=base, max_delay=max_delay, jitter="equal")
    cap = p.backoff_cap(attempt)
    assert cap / 2 <= p.backoff(attempt) <= cap
