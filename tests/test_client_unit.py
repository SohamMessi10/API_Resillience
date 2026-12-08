"""ResilientClient unit tests: httpx.MockTransport + FakeClock, no network, no real sleeps."""

from __future__ import annotations

import random

import httpx
import pytest

from resilab import FakeClock, ResilientClient, RetriesExhausted, RetryPolicy, attempt_history
from resilab.events import AttemptEvent

from .conftest import make_client


def expected_full_jitter(seed: int, attempts: int, base=0.1, mult=2.0, cap=5.0) -> list[float]:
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
