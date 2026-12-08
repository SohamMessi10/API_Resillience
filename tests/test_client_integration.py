"""ResilientClient against the real FastAPI app, in-process via httpx.ASGITransport.

Client and server share one FakeClock, so a client sleep (backoff or
Retry-After) moves server time too and nothing sleeps for real.
"""

from __future__ import annotations

import random
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from mock_server import create_app
from resilab import FakeClock, ResilientClient, RetryPolicy, attempt_history


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def app(clock: FakeClock) -> FastAPI:
    return create_app(seed=11, clock=clock)


@pytest.fixture
async def client(app: FastAPI, clock: FakeClock) -> AsyncIterator[ResilientClient]:
    async with ResilientClient(
        policy=RetryPolicy(max_attempts=5, rng=random.Random(3)),
        clock=clock,
        transport=httpx.ASGITransport(app=app),
        base_url="http://mock",
    ) as c:
        yield c


async def server_stats(client: ResilientClient) -> dict:
    return (await client.get("/admin/stats")).json()


# 15.
async def test_fail_then_ok_recovers_through_the_client(
    client: ResilientClient, clock: FakeClock
) -> None:
    response = await client.get("/fail-then-ok", params={"n": 2, "key": "it-15"})
    assert response.status_code == 200
    assert response.json()["call"] == 3
    assert [e.decision for e in attempt_history(response)] == ["retry", "retry", "success"]
    assert len(clock.sleeps) == 2
    assert (await server_stats(client))["by_status"] == {"200": 1, "503": 2}


async def test_too_many_failures_returns_last_503(client: ResilientClient) -> None:
    response = await client.get("/fail-then-ok", params={"n": 10, "key": "it-15b"})
    assert response.status_code == 503
    assert len(attempt_history(response)) == 5


async def test_flaky_endpoint_mostly_recovers(client: ResilientClient) -> None:
    results = [
        (await client.get("/flaky", params={"fail_rate": 0.5, "seed": 5})).status_code
        for _ in range(50)
    ]
    # 5 attempts at 50% failure: a call fails only if all 5 fail (~3%).
    assert results.count(200) >= 45


# 16.
async def test_client_honors_server_retry_after_on_limited(clock: FakeClock) -> None:
    app = create_app(clock=clock, limited_rate=0.25, limited_capacity=1)
    async with ResilientClient(
        policy=RetryPolicy(rng=random.Random(0)),
        clock=clock,
        transport=httpx.ASGITransport(app=app),
        base_url="http://mock",
    ) as client:
        first = await client.get("/limited")
        second = await client.get("/limited")
    assert first.status_code == 200
    assert second.status_code == 200
    history = attempt_history(second)
    assert [e.status for e in history] == [429, 200]
    assert "Retry-After 4s" in history[0].reason
    # The client waited what the server asked (4 s at 0.25 tokens/s), not its
    # own sub-second backoff.
    assert clock.sleeps == [4.0]
