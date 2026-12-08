"""Property-based tests for TokenBucket and RetryBudget on a fake clock."""

import asyncio

from hypothesis import given
from hypothesis import strategies as st

from resilab.budget import RetryBudget
from resilab.clock import FakeClock
from resilab.ratelimit import TokenBucket

rates = st.floats(min_value=0.1, max_value=1000.0, allow_nan=False)
capacities = st.integers(min_value=1, max_value=50)
# Each step: idle for some time, then acquire some tokens (bounded by capacity later).
steps = st.lists(
    st.tuples(st.floats(min_value=0.0, max_value=5.0, allow_nan=False), st.integers(1, 50)),
    max_size=40,
)


@given(rates, capacities, steps)
def test_bucket_never_grants_more_than_capacity_plus_refill(
    rate: float, capacity: int, ops: list[tuple[float, int]]
) -> None:
    async def run() -> None:
        clock = FakeClock()
        bucket = TokenBucket(rate=rate, capacity=capacity, clock=clock)
        granted = 0
        for idle, n in ops:
            clock.advance(idle)
            n = min(n, capacity)
            waited = await bucket.acquire(n)
            granted += n
            assert waited >= 0.0
            # Budget available by now: the initial burst plus continuous refill.
            assert granted <= capacity + rate * clock.now() + 1e-6
            assert 0.0 <= bucket.tokens <= capacity

    asyncio.run(run())


@given(rates, capacities, st.floats(min_value=0.0, max_value=1e6, allow_nan=False))
def test_bucket_refill_is_capped(rate: float, capacity: int, idle: float) -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=rate, capacity=capacity, clock=clock)
    assert bucket.try_acquire(capacity)
    clock.advance(idle)
    assert bucket.tokens <= capacity


@given(
    st.floats(min_value=0.0, max_value=2.0, allow_nan=False),
    st.integers(min_value=0, max_value=20),
    st.lists(st.sampled_from(["call", "retry", "tick"]), max_size=200),
)
def test_budget_grants_only_within_allowance(
    ratio: float, min_retries: int, ops: list[str]
) -> None:
    # The guarantee is checked when a retry is granted. Later, the calls that
    # justified it can leave the window before the retry does, so "retries <=
    # allowed" is NOT an invariant at every instant (see the test below).
    clock = FakeClock()
    budget = RetryBudget(ratio=ratio, min_retries=min_retries, window=10.0, clock=clock)
    for op in ops:
        if op == "call":
            budget.record_call()
        elif op == "retry":
            before = budget.retries_in_window
            if budget.try_spend():
                assert budget.retries_in_window == before + 1
                assert budget.retries_in_window <= budget.allowed() + 1e-9
            else:
                assert before + 1 > budget.allowed()
        else:
            clock.advance(1.0)


def test_budget_allowance_can_drop_below_retries_already_made() -> None:
    clock = FakeClock()
    budget = RetryBudget(ratio=1.0, min_retries=0, window=10.0, clock=clock)
    budget.record_call()
    clock.advance(5)
    assert budget.try_spend()
    clock.advance(5)  # the call leaves the window; the retry has not yet
    assert budget.retries_in_window == 1
    assert budget.allowed() == 0
    assert not budget.try_spend()
