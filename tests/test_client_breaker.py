"""ResilientClient + CircuitBreaker (MockTransport + FakeClock, plus one mock-server test)."""

from __future__ import annotations

import random
from collections.abc import Iterable
from typing import Any

import httpx
import pytest

from mock_server import create_app
from resilab import (
    CircuitBreaker,
    CircuitOpen,
    DeadlineExceeded,
    FakeClock,
    HostCircuitBreakers,
    ResilientClient,
    RetriesExhausted,
    RetryPolicy,
    TokenBucket,
    attempt_history,
)

from .conftest import Script, Step, make_client


def state(breaker: CircuitBreaker) -> str:
    return breaker.state  # read via a function: the property changes over time


def with_breaker(
    steps: Iterable[Step], threshold: int = 3, timeout: float = 5.0, **policy_kwargs: Any
) -> tuple[ResilientClient, Script, FakeClock, CircuitBreaker]:
    client, script, clock = make_client(steps, **policy_kwargs)
    breaker = CircuitBreaker(failure_threshold=threshold, recovery_timeout=timeout, clock=clock)
    client.circuit_breaker = breaker
    return client, script, clock, breaker


async def test_open_circuit_fails_fast_without_sending() -> None:
    client, script, clock, breaker = with_breaker([503], threshold=2, max_attempts=1)
    async with client:
        for _ in range(2):
            assert (await client.get("/x")).status_code == 503
        assert state(breaker) == "open"
        with pytest.raises(CircuitOpen) as info:
            await client.get("/x")
    assert script.calls == 2
    assert info.value.attempts == 0
    assert info.value.retry_in == pytest.approx(5.0)
    assert clock.sleeps == []


async def test_breaker_tripping_mid_call_stops_retries_without_sleeping_again() -> None:
    client, script, clock, _ = with_breaker([503], threshold=2, max_attempts=5)
    async with client:
        with pytest.raises(CircuitOpen) as info:
            await client.get("/x")
    assert script.calls == 2
    assert len(clock.sleeps) == 1  # slept after attempt 1, not after attempt 2
    assert [e.decision for e in info.value.history] == ["retry", "give_up"]
    assert info.value.history[-1].reason == "status 503; circuit opened"
    assert info.value.last_response is not None
    assert info.value.last_response.status_code == 503


async def test_transport_errors_count_as_failures() -> None:
    client, script, _, breaker = with_breaker(
        [httpx.ConnectError("down")], threshold=3, max_attempts=5
    )
    async with client:
        with pytest.raises(CircuitOpen) as info:
            await client.get("/x")
    assert script.calls == 3
    assert state(breaker) == "open"
    assert isinstance(info.value.__cause__, httpx.ConnectError)


async def test_exhaustion_on_the_tripping_attempt_reports_exhaustion() -> None:
    # The last allowed attempt also trips the breaker: RetriesExhausted is the
    # accurate outcome for this call; the *next* call sees CircuitOpen.
    client, _, _, breaker = with_breaker([httpx.ConnectError("down")], threshold=3, max_attempts=3)
    async with client:
        with pytest.raises(RetriesExhausted):
            await client.get("/x")
        assert state(breaker) == "open"
        with pytest.raises(CircuitOpen):
            await client.get("/x")


async def test_half_open_probe_success_closes_the_circuit() -> None:
    client, script, clock, breaker = with_breaker([503, 503, 200], threshold=2, max_attempts=1)
    async with client:
        await client.get("/x")
        await client.get("/x")
        clock.advance(5.0)
        assert state(breaker) == "half_open"
        response = await client.get("/x")
    assert response.status_code == 200
    assert state(breaker) == "closed"
    assert script.calls == 3


async def test_failed_probe_reopens() -> None:
    client, _, clock, breaker = with_breaker([503], threshold=2, max_attempts=1)
    async with client:
        await client.get("/x")
        await client.get("/x")
        clock.advance(5.0)
        assert (await client.get("/x")).status_code == 503
        assert state(breaker) == "open"
        with pytest.raises(CircuitOpen):
            await client.get("/x")


@pytest.mark.parametrize("status", [400, 404, 200])
async def test_responses_below_500_reset_the_failure_count(status: int) -> None:
    client, _, _, breaker = with_breaker([503, 503, status, 503, 503], threshold=3, max_attempts=1)
    async with client:
        for _ in range(5):
            await client.get("/x")
    assert state(breaker) == "closed"
    assert breaker.consecutive_failures == 2


@pytest.mark.parametrize("status", [429, 501])
async def test_429_and_non_retryable_5xx_are_neutral(status: int) -> None:
    client, _, _, breaker = with_breaker([503, 503, status, 503], threshold=3, max_attempts=1)
    async with client:
        for _ in range(4):
            await client.get("/x")
    assert state(breaker) == "open"  # the neutral response neither reset nor counted


async def test_non_retryable_exception_frees_the_probe_slot() -> None:
    client, _, clock, breaker = with_breaker(
        [503, ValueError("caller bug"), 200], threshold=1, max_attempts=1
    )
    async with client:
        await client.get("/x")
        clock.advance(5.0)
        with pytest.raises(ValueError):
            await client.get("/x")
        assert state(breaker) == "half_open"
        assert (await client.get("/x")).status_code == 200
    assert state(breaker) == "closed"


async def test_breaker_against_mock_server_outage() -> None:
    clock = FakeClock()
    app = create_app(clock=clock)
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=2.0, clock=clock)
    async with ResilientClient(
        policy=RetryPolicy(max_attempts=4, base_delay=0.1, rng=random.Random(0)),
        clock=clock,
        circuit_breaker=breaker,
        transport=httpx.ASGITransport(app=app),
        base_url="http://mock",
    ) as client:
        await client.post("/admin/outage", json={"duration_s": 6})
        with pytest.raises(CircuitOpen):
            await client.get("/ok")
        refused = 0
        while clock.now() < 6.0:
            try:
                await client.get("/ok")
            except CircuitOpen as exc:
                refused += 1
                clock.advance(max(exc.retry_in, 0.5))
        response = await client.get("/ok")
        stats = (await client.get("/admin/stats")).json()
    assert response.status_code == 200
    assert attempt_history(response)[-1].decision == "success"
    assert state(breaker) == "closed"
    assert refused >= 1
    # Without a breaker every call would send up to 4 requests during the outage.
    assert stats["by_status"]["503"] <= 3 + 3  # tripping attempts + one probe per 2 s window


async def test_rate_limit_refusal_releases_the_half_open_probe() -> None:
    # If the limiter refuses (deadline too short), the probe was never sent:
    # the slot must be freed, or the breaker would stay half-open forever.
    client, script, clock, breaker = with_breaker([503, 200], threshold=1, max_attempts=1)
    bucket = TokenBucket(rate=0.1, capacity=1, clock=clock)
    async with client:
        await client.get("/x")  # trips the breaker; uses no token (no limiter yet)
        clock.advance(5.0)
        await bucket.acquire()  # empty the bucket: next token in 10 s
        client.rate_limiter = bucket
        with pytest.raises(DeadlineExceeded, match="rate-limit"):
            await client.get("/x", deadline=1.0)
        assert state(breaker) == "half_open"
        client.rate_limiter = None
        assert (await client.get("/x")).status_code == 200
    assert script.calls == 2
    assert state(breaker) == "closed"


async def test_response_inside_circuit_open_carries_history() -> None:
    client, _, _, _ = with_breaker([503], threshold=1, max_attempts=3)
    async with client:
        with pytest.raises(CircuitOpen) as info:
            await client.get("/x")
    response = info.value.last_response
    assert response is not None
    assert attempt_history(response) == info.value.history


async def test_per_host_breakers_isolate_a_failing_host() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503 if request.url.host == "down.example" else 200)

    registry = HostCircuitBreakers(failure_threshold=2, clock=clock)
    async with ResilientClient(
        policy=RetryPolicy(max_attempts=1),
        clock=clock,
        circuit_breaker=registry,
        transport=httpx.MockTransport(handler),
    ) as client:
        for _ in range(2):
            await client.get("http://down.example/x")
        with pytest.raises(CircuitOpen):
            await client.get("http://down.example/x")
        # A single shared breaker would refuse this too.
        assert (await client.get("http://up.example/x")).status_code == 200
    assert state(registry.for_host("down.example")) == "open"
    assert state(registry.for_host("up.example")) == "closed"


async def test_per_host_breaker_uses_base_url_host() -> None:
    clock = FakeClock()
    registry = HostCircuitBreakers(failure_threshold=1, clock=clock)
    client, _, _ = make_client([503], clock=clock, max_attempts=1)
    client.circuit_breaker = registry
    async with client:
        await client.get("/x")
    assert registry.hosts() == ["test"]


async def test_failure_rate_breaker_opens_on_an_intermittently_failing_server() -> None:
    # Two 503s, then a 200, over and over: never three failures in a row, so a
    # consecutive-count breaker with threshold 3 would stay closed for ever.
    client, script, clock = make_client([503, 503, 200] * 10, max_attempts=1)
    breaker = CircuitBreaker(
        failure_threshold=3,
        clock=clock,
        failure_rate_threshold=0.5,
        minimum_calls=10,
        window=60.0,
    )
    client.circuit_breaker = breaker
    statuses = []
    async with client:
        for _ in range(10):
            statuses.append((await client.get("/x")).status_code)
            await clock.sleep(0.1)
        assert statuses == [503, 503, 200] * 3 + [503]
        assert state(breaker) == "open"  # 7 of 10 failed
        with pytest.raises(CircuitOpen):
            await client.get("/x")
    assert script.calls == 10  # the refused call never reached the server
