"""ResilientClient unit tests: httpx.MockTransport + FakeClock, no network, no real sleeps."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections.abc import Callable
from email.utils import formatdate

import httpx
import pytest

from resilab import (
    DeadlineExceeded,
    FakeClock,
    ResilientClient,
    RetriesExhausted,
    RetryBudget,
    RetryPolicy,
    TokenBucket,
    attempt_history,
)
from resilab.events import AttemptEvent

from .conftest import Step, make_client


def expected_full_jitter(
    seed: int, attempts: int, base: float = 0.1, mult: float = 2.0, cap: float = 5.0
) -> list[float]:
    rng = random.Random(seed)
    return [rng.uniform(0, min(cap, base * mult ** (n - 1))) for n in range(1, attempts + 1)]


# 1. Transient failures then success, with the exact jittered sleeps.
async def test_503_503_200_recovers_with_seeded_jitter() -> None:
    client, script, clock = make_client([503, 503, 200], seed=1234)
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert script.calls == 3
    assert clock.sleeps == pytest.approx(expected_full_jitter(1234, 2))
    history = attempt_history(response)
    assert [e.decision for e in history] == ["retry", "retry", "success"]
    assert [e.status for e in history] == [503, 503, 200]
    assert [e.delay for e in history[:2]] == pytest.approx(clock.sleeps)


# 2. Client errors are final.
@pytest.mark.parametrize("status", [400, 401, 404, 409, 422])
async def test_4xx_is_returned_after_one_attempt(status: int) -> None:
    client, script, clock = make_client([status, 200])
    async with client:
        response = await client.get("/thing")
    assert response.status_code == status
    assert script.calls == 1
    assert clock.sleeps == []
    assert attempt_history(response)[0].decision == "give_up"


async def test_non_retryable_5xx_is_returned_unchanged() -> None:
    client, script, _ = make_client([501])
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 501
    assert script.calls == 1


# 3. POST/PATCH only retry with an Idempotency-Key.
@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_unsafe_method_without_key_is_sent_once(method: str) -> None:
    client, script, clock = make_client([503, 200])
    async with client:
        response = await client.request(method, "/orders", json={"sku": "a"})
    assert response.status_code == 503
    assert script.calls == 1
    assert clock.sleeps == []
    assert "Idempotency-Key" in attempt_history(response)[0].reason


@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_unsafe_method_with_key_is_retried(method: str) -> None:
    client, script, _ = make_client([503, 503, 201])
    async with client:
        response = await client.request(
            method, "/orders", json={"sku": "a"}, headers={"Idempotency-Key": "k-1"}
        )
    assert response.status_code == 201
    assert script.calls == 3
    assert {r.headers["Idempotency-Key"] for r in script.requests} == {"k-1"}
    assert {r.content for r in script.requests} == {b'{"sku":"a"}'}


async def test_post_without_key_is_not_retried_on_connect_error() -> None:
    client, script, _ = make_client([httpx.ConnectError("refused"), 200])
    async with client:
        with pytest.raises(RetriesExhausted) as info:
            await client.post("/orders")
    assert script.calls == 1
    assert info.value.attempts == 1


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "PUT", "DELETE"])
async def test_idempotent_methods_are_retried(method: str) -> None:
    client, script, _ = make_client([503, 200])
    async with client:
        response = await client.request(method, "/thing")
    assert response.status_code == 200
    assert script.calls == 2


# 7. max_attempts and exhaustion.
async def test_retryable_status_exhaustion_returns_last_response() -> None:
    client, script, clock = make_client([503], max_attempts=3)
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 503
    assert script.calls == 3
    assert len(clock.sleeps) == 2
    history = attempt_history(response)
    assert [e.decision for e in history] == ["retry", "retry", "give_up"]
    assert history[-1].reason == "max_attempts reached"


async def test_exception_exhaustion_raises_with_full_history() -> None:
    client, script, _ = make_client([httpx.ConnectError("refused")], max_attempts=4)
    async with client:
        with pytest.raises(RetriesExhausted) as info:
            await client.get("/thing")
    err = info.value
    assert script.calls == 4
    assert err.attempts == 4
    assert [e.attempt for e in err.history] == [1, 2, 3, 4]
    assert all(e.exception_type == "ConnectError" for e in err.history)
    assert isinstance(err.__cause__, httpx.ConnectError)
    assert err.last_exception is err.__cause__


async def test_max_attempts_one_means_no_retry() -> None:
    client, script, clock = make_client([503, 200], max_attempts=1)
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 503
    assert script.calls == 1
    assert clock.sleeps == []


# 8. Exception classification.
@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectTimeout("connect timed out"),
        httpx.ReadTimeout("read timed out"),
        httpx.ConnectError("refused"),
        httpx.RemoteProtocolError("server disconnected"),
    ],
)
async def test_transport_errors_are_retried(exc: Exception) -> None:
    client, script, _ = make_client([exc, 200])
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert script.calls == 2
    assert attempt_history(response)[0].exception_type == type(exc).__name__


async def test_unrelated_exception_propagates_without_retry() -> None:
    events: list[AttemptEvent] = []
    client, script, clock = make_client([ValueError("bug in a hook"), 200], events=events)
    async with client:
        with pytest.raises(ValueError, match="bug in a hook"):
            await client.get("/thing")
    assert script.calls == 1
    assert clock.sleeps == []
    assert events[-1].decision == "give_up"
    assert events[-1].exception_type == "ValueError"


async def test_exception_from_httpx_event_hook_is_not_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    async def hook(request: httpx.Request) -> None:
        raise ValueError("hook failed")

    async with ResilientClient(
        clock=FakeClock(),
        transport=httpx.MockTransport(handler),
        event_hooks={"request": [hook]},
    ) as client:
        with pytest.raises(ValueError, match="hook failed"):
            await client.get("http://test/x")
    assert calls == 0


# 9. Deterministic backoff without jitter.
async def test_no_jitter_backoff_is_exact_geometric_sequence() -> None:
    client, _, clock = make_client(
        [503], jitter="none", max_attempts=8, base_delay=0.1, max_delay=1.0
    )
    async with client:
        await client.get("/thing")
    assert clock.sleeps == pytest.approx([0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 1.0])


# Events and plumbing.
async def test_events_are_emitted_per_attempt() -> None:
    events: list[AttemptEvent] = []
    client, _, _ = make_client([httpx.ReadTimeout("slow"), 502, 200], events=events)
    async with client:
        await client.get("/thing")
    assert [(e.attempt, e.status, e.exception_type, e.decision) for e in events] == [
        (1, None, "ReadTimeout", "retry"),
        (2, 502, None, "retry"),
        (3, 200, None, "success"),
    ]
    assert all(e.method == "GET" and e.url == "http://test/thing" for e in events)
    assert events[-1].delay == 0.0


async def test_attempt_timeout_is_passed_to_httpx() -> None:
    client, script, _ = make_client([200])
    client.attempt_timeout = 2.5
    async with client:
        await client.get("/thing")
    assert script.requests[0].extensions["timeout"] == {
        "connect": 2.5,
        "read": 2.5,
        "write": 2.5,
        "pool": 2.5,
    }


async def test_per_call_timeout_kwarg_is_rejected() -> None:
    client, _, _ = make_client([200])
    async with client:
        with pytest.raises(TypeError):
            await client.get("/thing", timeout=1)


async def test_external_client_is_not_closed() -> None:
    inner = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))

    async with ResilientClient(client=inner, policy=RetryPolicy()) as client:
        assert (await client.get("http://test/")).status_code == 200
    assert not inner.is_closed
    await inner.aclose()


def test_client_and_kwargs_are_mutually_exclusive() -> None:

    with pytest.raises(TypeError):
        ResilientClient(client=httpx.AsyncClient(), base_url="http://x")


# 5/6. Deadline.
def latency_handler(
    clock: FakeClock, rng: random.Random, fail_rate: float = 0.6
) -> Callable[[httpx.Request], httpx.Response]:
    """Simulates a slow, flaky server on fake time, honoring httpx's read timeout."""

    def handler(request: httpx.Request) -> httpx.Response:
        latency = rng.uniform(0, 1.5)
        timeout = request.extensions["timeout"]["read"]
        if latency > timeout:
            clock.advance(timeout)
            raise httpx.ReadTimeout("simulated", request=request)
        clock.advance(latency)
        return httpx.Response(503 if rng.random() < fail_rate else 200)

    return handler


@pytest.mark.parametrize("seed", range(200))
async def test_total_elapsed_never_exceeds_deadline(seed: int) -> None:
    rng = random.Random(seed)
    clock = FakeClock()
    deadline = rng.uniform(0.5, 4.0)
    policy = RetryPolicy(max_attempts=10, base_delay=0.2, rng=random.Random(seed))
    async with ResilientClient(
        policy=policy,
        clock=clock,
        attempt_timeout=1.0,
        deadline=deadline,
        transport=httpx.MockTransport(latency_handler(clock, rng)),
    ) as client:
        try:
            response = await client.get("http://test/x")
        except (DeadlineExceeded, RetriesExhausted):
            pass
        else:
            assert response.status_code in (200, 503)
    assert clock.now() <= deadline + 1e-9


async def test_attempt_timeout_shrinks_to_remaining_deadline() -> None:
    client, script, _ = make_client([503, 503, 200], jitter="none", base_delay=0.5)
    client.attempt_timeout = 10.0
    async with client:
        await client.get("/thing", deadline=2.0)
    reads = [r.extensions["timeout"]["read"] for r in script.requests]
    assert reads == pytest.approx([2.0, 1.5, 0.5])


async def test_backoff_that_cannot_fit_raises_before_sleeping() -> None:
    events: list[AttemptEvent] = []
    client, script, clock = make_client([503], events=events, jitter="none", base_delay=1.0)
    async with client:
        with pytest.raises(DeadlineExceeded) as info:
            await client.get("/thing", deadline=0.5)
    assert script.calls == 1
    assert clock.sleeps == []
    assert info.value.last_response is not None
    assert info.value.last_response.status_code == 503
    assert events[-1].decision == "give_up"
    assert "does not fit" in events[-1].reason


async def test_deadline_exceeded_chains_last_transport_error() -> None:
    client, _, _ = make_client([httpx.ConnectError("down")], jitter="none", base_delay=1.0)
    async with client:
        with pytest.raises(DeadlineExceeded) as info:
            await client.get("/thing", deadline=1.5)
    err = info.value
    assert err.attempts == 2
    assert isinstance(err.__cause__, httpx.ConnectError)
    assert err.last_response is None


async def test_client_default_deadline_and_per_call_override() -> None:
    clock = FakeClock()
    script_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal script_calls
        script_calls += 1
        return httpx.Response(503)

    policy = RetryPolicy(jitter="none", base_delay=1.0, max_attempts=10)
    async with ResilientClient(
        policy=policy, clock=clock, deadline=1.5, transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(DeadlineExceeded):
            await client.get("http://test/")
        assert script_calls == 2  # sleep 1.0 fits, sleep 2.0 does not
        script_calls = 0
        with pytest.raises(DeadlineExceeded):
            await client.get("http://test/", deadline=3.5)
        assert script_calls == 3


@pytest.mark.parametrize("bad", [0, -1])
async def test_non_positive_deadline_rejected(bad: float) -> None:
    client, _, _ = make_client([200])
    async with client:
        with pytest.raises(ValueError):
            await client.get("/thing", deadline=bad)
    with pytest.raises(ValueError):
        ResilientClient(deadline=bad)


async def test_real_clock_deadline_cuts_a_hung_attempt() -> None:
    # The one unit test that uses real time (~50 ms): proves the deadline bounds
    # an attempt even when the transport ignores httpx's per-phase timeout.
    async def hang(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200)

    async with ResilientClient(transport=httpx.MockTransport(hang)) as client:
        started = time.perf_counter()
        with pytest.raises(DeadlineExceeded) as info:
            await client.get("http://test/", deadline=0.05)
    assert time.perf_counter() - started < 1.0
    assert info.value.history[-1].reason == "deadline reached mid-attempt"


# 4/5. Retry-After.
def retry_after(status: int, value: str) -> httpx.Response:
    return httpx.Response(status, headers={"Retry-After": value})


async def test_retry_after_seconds_is_honored() -> None:
    client, script, clock = make_client([retry_after(429, "2"), 200])
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert script.calls == 2
    assert clock.sleeps == [2.0]
    assert "Retry-After 2s" in attempt_history(response)[0].reason


async def test_retry_after_http_date_is_honored() -> None:
    now = 1_700_000_000.0
    clock = FakeClock()
    script_steps: list[Step] = [retry_after(503, formatdate(now + 3, usegmt=True)), 200]
    client, _, _ = make_client(script_steps, clock=clock, wall_time=lambda: now)
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert clock.sleeps == pytest.approx([3.0])


async def test_retry_after_never_shortens_backoff() -> None:
    client, _, clock = make_client([retry_after(503, "0"), 200], jitter="none", base_delay=0.4)
    async with client:
        response = await client.get("/thing")
    assert clock.sleeps == [0.4]
    assert "below backoff" in attempt_history(response)[0].reason


async def test_garbage_retry_after_is_ignored_and_noted() -> None:
    client, _, clock = make_client([retry_after(429, "soon-ish"), 200], jitter="none")
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert clock.sleeps == [0.1]
    assert "ignored invalid Retry-After 'soon-ish'" in attempt_history(response)[0].reason


async def test_retry_after_is_clamped_to_max() -> None:
    client, _, clock = make_client([retry_after(503, "600"), 200], max_retry_after=7.0)
    async with client:
        response = await client.get("/thing")
    assert clock.sleeps == [7.0]
    assert "clamped to 7s" in attempt_history(response)[0].reason


async def test_retry_after_can_be_disabled() -> None:
    client, _, clock = make_client(
        [retry_after(503, "20"), 200], jitter="none", respect_retry_after=False
    )
    async with client:
        await client.get("/thing")
    assert clock.sleeps == [0.1]


async def test_retry_after_beyond_deadline_fails_fast_without_sleeping() -> None:
    events: list[AttemptEvent] = []
    client, script, clock = make_client([retry_after(503, "10"), 200], events=events)
    async with client:
        with pytest.raises(DeadlineExceeded) as info:
            await client.get("/thing", deadline=5.0)
    assert script.calls == 1
    assert clock.sleeps == []
    assert clock.now() == 0.0
    assert info.value.last_response is not None
    assert info.value.last_response.status_code == 503
    assert "Retry-After 10s" in events[-1].reason


async def test_retry_after_on_non_retryable_status_is_ignored() -> None:
    client, script, clock = make_client([retry_after(400, "1"), 200])
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 400
    assert script.calls == 1
    assert clock.sleeps == []


# Rate limiter hookup.
async def test_every_attempt_including_retries_takes_a_token() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=2, clock=clock)
    client, script, _ = make_client([503, 503, 200], clock=clock, jitter="none", base_delay=0.0)
    client.rate_limiter = bucket
    async with client:
        response = await client.get("/thing")
    assert response.status_code == 200
    assert script.calls == 3
    # Two tokens were in the bucket; the third attempt waited a full second.
    assert clock.sleeps == pytest.approx([0.0, 0.0, 1.0])


async def test_rate_limit_wait_beyond_deadline_raises_without_sleeping() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=0.1, capacity=1, clock=clock)
    await bucket.acquire()  # empty it: next token in 10 s
    client, script, _ = make_client([200], clock=clock)
    client.rate_limiter = bucket
    async with client:
        with pytest.raises(DeadlineExceeded, match="rate-limit"):
            await client.get("/thing", deadline=2.0)
    assert script.calls == 0
    assert clock.sleeps == []


async def test_rate_limit_wait_counts_against_deadline() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=2, capacity=1, clock=clock)
    await bucket.acquire()
    client, script, _ = make_client([200], clock=clock)
    client.rate_limiter = bucket
    async with client:
        await client.get("/thing", deadline=2.0)
    assert clock.sleeps == [0.5]
    assert script.requests[0].extensions["timeout"]["read"] == pytest.approx(1.5)


# Logging.
async def test_attempts_are_logged_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    client, _, _ = make_client([503, 200])
    with caplog.at_level(logging.DEBUG, logger="resilab"):
        async with client:
            await client.get("/thing")
    messages = [r.getMessage() for r in caplog.records if r.name == "resilab"]
    assert len(messages) == 2
    assert "attempt=1 GET http://test/thing status=503" in messages[0]
    assert "decision=retry" in messages[0]
    assert "decision=success" in messages[1]


async def test_failing_event_callback_does_not_break_the_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(event: AttemptEvent) -> None:
        raise RuntimeError("metrics backend down")

    client, script, _ = make_client([503, 200])
    client._on_event = broken
    with caplog.at_level(logging.ERROR, logger="resilab"):
        async with client:
            response = await client.get("/thing")
    assert response.status_code == 200
    assert script.calls == 2
    assert sum("on_event callback raised" in r.getMessage() for r in caplog.records) == 2


async def test_timeout_error_raised_by_the_request_is_not_mistaken_for_the_deadline() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise TimeoutError("raised by user code, not by the deadline")

    async with ResilientClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(TimeoutError) as info:
            await client.get("http://test/", deadline=30)
    assert not isinstance(info.value, DeadlineExceeded)


# Retry budget.
async def test_retry_budget_caps_retries_across_calls() -> None:
    client, script, clock = make_client([503], max_attempts=4)
    client.retry_budget = RetryBudget(ratio=0.5, min_retries=0, clock=clock)
    async with client:
        responses = [await client.get("/x") for _ in range(4)]
    # 4 calls -> at most 2 retries in the window; without a budget: 4 x 3 = 12.
    assert script.calls == 4 + 2
    assert all(r.status_code == 503 for r in responses)
    last = attempt_history(responses[-1])
    assert last[-1].reason == "status 503; retry budget exhausted"


async def test_retry_budget_exhausted_on_exception_raises_retries_exhausted() -> None:
    client, script, clock = make_client([httpx.ConnectError("down")], max_attempts=4)
    client.retry_budget = RetryBudget(ratio=0.0, min_retries=1, clock=clock)
    async with client:
        with pytest.raises(RetriesExhausted, match="retry budget exhausted"):
            await client.get("/x")
    assert script.calls == 2


async def test_retry_refused_by_deadline_does_not_spend_budget() -> None:
    client, _, clock = make_client([503], jitter="none", base_delay=1.0)
    budget = RetryBudget(ratio=0.0, min_retries=1, clock=clock)
    client.retry_budget = budget
    async with client:
        with pytest.raises(DeadlineExceeded):
            await client.get("/x", deadline=0.5)
    assert budget.retries_in_window == 0


# Plumbing coverage.
@pytest.mark.parametrize("verb", ["get", "head", "options", "post", "put", "patch", "delete"])
async def test_verb_shortcuts_send_the_right_method(verb: str) -> None:
    client, script, _ = make_client([200])
    async with client:
        await getattr(client, verb)("/thing")
    assert script.requests[0].method == verb.upper()


@pytest.mark.parametrize("bad", [0, -1])
def test_non_positive_attempt_timeout_rejected(bad: float) -> None:
    with pytest.raises(ValueError):
        ResilientClient(attempt_timeout=bad)


class ExpiringClock(FakeClock):
    """A third-party clock whose timeout() fires immediately and has no expired()."""

    def timeout(self, seconds: float) -> contextlib.AbstractAsyncContextManager[object]:
        clock = self

        class _Expire:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *exc: object) -> None:
                clock.advance(seconds)  # the whole remaining budget is gone
                raise TimeoutError

        return _Expire()


async def test_deadline_detected_for_clocks_without_expired() -> None:
    clock = ExpiringClock()
    client, _, _ = make_client([200], clock=clock)
    async with client:
        with pytest.raises(DeadlineExceeded, match="during attempt"):
            await client.get("/thing", deadline=1.0)


async def test_rate_limit_wait_that_uses_the_whole_deadline_fails_without_sleeping() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=1, clock=clock)
    await bucket.acquire()  # next token in exactly 1 s
    client, script, _ = make_client([200], clock=clock)
    client.rate_limiter = bucket
    async with client:
        with pytest.raises(DeadlineExceeded, match="rate-limit wait exceeds"):
            await client.get("/thing", deadline=1.0)
    assert script.calls == 0
    assert clock.sleeps == []  # it used to sleep the full second, then fail


async def test_response_inside_deadline_exceeded_carries_history() -> None:
    client, _, _ = make_client([503], jitter="none", base_delay=1.0)
    async with client:
        with pytest.raises(DeadlineExceeded) as info:
            await client.get("/thing", deadline=0.5)
    response = info.value.last_response
    assert response is not None
    assert attempt_history(response) == info.value.history
    assert attempt_history(response)[-1].decision == "give_up"


async def test_query_string_is_kept_out_of_events_and_errors_by_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    events: list[AttemptEvent] = []
    client, script, _ = make_client([httpx.ConnectError("down")], events=events, max_attempts=2)
    with caplog.at_level(logging.DEBUG, logger="resilab"):
        async with client:
            with pytest.raises(RetriesExhausted) as info:
                await client.get("/thing?api_key=s3cret&page=2")
    assert script.requests[0].url.query == b"api_key=s3cret&page=2"  # still sent
    assert all(e.url == "http://test/thing" for e in events)
    assert "s3cret" not in str(info.value)
    assert not any("s3cret" in r.getMessage() for r in caplog.records)


async def test_log_query_opt_in_keeps_the_full_url() -> None:
    events: list[AttemptEvent] = []
    client, _, _ = make_client([200], events=events)
    client.log_query = True
    async with client:
        await client.get("/thing?page=2")
    assert events[0].url == "http://test/thing?page=2"
