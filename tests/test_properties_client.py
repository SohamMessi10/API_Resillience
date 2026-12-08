"""Property-based test of ResilientClient over arbitrary server behavior."""

from __future__ import annotations

import asyncio
import random

import httpx
from hypothesis import given, settings
from hypothesis import strategies as st

from resilab import (
    DeadlineExceeded,
    FakeClock,
    ResilientClient,
    RetriesExhausted,
    RetryPolicy,
    attempt_history,
)
from resilab.events import AttemptEvent

STATUSES = [200, 201, 400, 404, 408, 429, 500, 501, 502, 503, 504]
outcome = st.one_of(
    st.sampled_from(STATUSES).map(lambda s: ("status", s)),
    st.just(("connect_error", 0)),
    st.just(("read_timeout", 0)),
)


@settings(max_examples=200)
@given(
    outcomes=st.lists(outcome, min_size=1, max_size=12),
    max_attempts=st.integers(min_value=1, max_value=8),
    deadline=st.one_of(st.none(), st.floats(min_value=0.05, max_value=5.0)),
    retry_after=st.one_of(st.none(), st.sampled_from(["0", "1", "3", "garbage", "-1"])),
    method=st.sampled_from(["GET", "POST"]),
    seed=st.integers(),
)
def test_client_always_terminates_within_its_limits(
    outcomes: list[tuple[str, int]],
    max_attempts: int,
    deadline: float | None,
    retry_after: str | None,
    method: str,
    seed: int,
) -> None:
    clock = FakeClock()
    sent = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sent
        kind, status = outcomes[min(sent, len(outcomes) - 1)]
        sent += 1
        if kind == "connect_error":
            raise httpx.ConnectError("down", request=request)
        if kind == "read_timeout":
            raise httpx.ReadTimeout("slow", request=request)
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return httpx.Response(status, headers=headers)

    events: list[AttemptEvent] = []

    async def run() -> None:
        async with ResilientClient(
            policy=RetryPolicy(max_attempts=max_attempts, rng=random.Random(seed)),
            clock=clock,
            deadline=deadline,
            on_event=events.append,
            transport=httpx.MockTransport(handler),
        ) as client:
            try:
                response = await client.request(method, "http://test/")
            except (RetriesExhausted, DeadlineExceeded) as exc:
                assert list(exc.history) == events
            else:
                assert list(attempt_history(response)) == events

    asyncio.run(run())

    assert 1 <= sent <= max_attempts
    assert len(events) == sent
    assert [e.attempt for e in events] == list(range(1, sent + 1))
    assert all(e.decision == "retry" for e in events[:-1])
    assert events[-1].decision in ("success", "give_up")
    if deadline is not None:
        assert clock.now() <= deadline
    if method == "POST":
        assert sent == 1  # never retried without an Idempotency-Key
