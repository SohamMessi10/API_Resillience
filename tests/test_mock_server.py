"""The mock server on its own, in-process through httpx.ASGITransport."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest

from mock_server import create_app
from resilab import FakeClock


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
async def http(clock: FakeClock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(seed=7, clock=clock)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://mock"
    ) as client:
        yield client


async def test_ok(http: httpx.AsyncClient) -> None:
    r = await http.get("/ok")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


@pytest.mark.parametrize("code", [200, 404, 429, 503])
async def test_status_echo(http: httpx.AsyncClient, code: int) -> None:
    assert (await http.get(f"/status/{code}")).status_code == code


async def test_status_out_of_range(http: httpx.AsyncClient) -> None:
    assert (await http.get("/status/999")).status_code == 400


async def test_slow_sleeps_on_server_clock(http: httpx.AsyncClient, clock: FakeClock) -> None:
    r = await http.get("/slow", params={"delay": 1.25})
    assert r.json() == {"slept": 1.25}
    assert clock.sleeps == [1.25]


async def test_stats_count_by_status_and_skip_admin(http: httpx.AsyncClient) -> None:
    await http.get("/ok")
    await http.get("/status/503")
    await http.get("/status/503")
    await http.get("/admin/stats")
    stats = (await http.get("/admin/stats")).json()
    assert stats == {
        "total": 3,
        "by_status": {"200": 1, "503": 2},
        "outage_active": False,
        "timeline_dropped": 0,
    }


async def test_reset_clears_stats(http: httpx.AsyncClient) -> None:
    await http.get("/ok")
    assert (await http.post("/admin/reset")).status_code == 200
    assert (await http.get("/admin/stats")).json()["total"] == 0


async def test_flaky_is_reproducible_per_seed() -> None:
    async def run() -> list[int]:
        app = create_app(seed=1, clock=FakeClock())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://m") as c:
            return [
                (await c.get("/flaky", params={"fail_rate": 0.5, "seed": 99})).status_code
                for _ in range(40)
            ]

    first, second = await run(), await run()
    assert first == second
    assert set(first) == {200, 503}


@pytest.mark.parametrize(("rate", "expected"), [(0.0, {200}), (1.0, {503})])
async def test_flaky_extremes(http: httpx.AsyncClient, rate: float, expected: set[int]) -> None:
    codes = {(await http.get("/flaky", params={"fail_rate": rate})).status_code for _ in range(20)}
    assert codes == expected


async def test_flaky_rejects_bad_rate(http: httpx.AsyncClient) -> None:
    assert (await http.get("/flaky", params={"fail_rate": 2})).status_code == 400


async def test_fail_then_ok_counts_per_key(http: httpx.AsyncClient) -> None:
    codes = [(await http.get("/fail-then-ok?n=2&key=a")).status_code for _ in range(4)]
    assert codes == [503, 503, 200, 200]
    assert (await http.get("/fail-then-ok?n=2&key=b")).status_code == 503
    assert (await http.get("/fail-then-ok?n=1&key=c&status=502")).status_code == 502


async def test_reset_restarts_fail_counters(http: httpx.AsyncClient) -> None:
    assert (await http.get("/fail-then-ok?n=1&key=r")).status_code == 503
    assert (await http.get("/fail-then-ok?n=1&key=r")).status_code == 200
    await http.post("/admin/reset")
    assert (await http.get("/fail-then-ok?n=1&key=r")).status_code == 503


async def test_limited_returns_429_with_retry_after_when_empty(clock: FakeClock) -> None:
    app = create_app(clock=clock, limited_rate=0.5, limited_capacity=2)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
        assert (await c.get("/limited")).status_code == 200
        assert (await c.get("/limited")).status_code == 200
        r = await c.get("/limited")
        assert r.status_code == 429
        assert r.headers["Retry-After"] == "2"  # one token at 0.5/s takes 2 s
        clock.advance(2)
        assert (await c.get("/limited")).status_code == 200


async def test_orders_without_key_create_every_time(http: httpx.AsyncClient) -> None:
    a = await http.post("/orders", json={"sku": "x"})
    b = await http.post("/orders", json={"sku": "x"})
    assert (a.status_code, b.status_code) == (201, 201)
    assert a.json()["id"] != b.json()["id"]
    assert (await http.get("/orders/count")).json() == {"count": 2}


async def test_orders_with_key_replay_the_same_order(http: httpx.AsyncClient) -> None:
    headers = {"Idempotency-Key": "order-1"}
    a = await http.post("/orders", json={"sku": "x"}, headers=headers)
    b = await http.post("/orders", json={"sku": "x"}, headers=headers)
    assert a.json() == b.json()
    assert "Idempotent-Replayed" not in a.headers
    assert b.headers["Idempotent-Replayed"] == "true"
    assert (await http.get("/orders/count")).json() == {"count": 1}


async def test_orders_key_reuse_with_different_body_is_rejected(http: httpx.AsyncClient) -> None:
    headers = {"Idempotency-Key": "order-2"}
    await http.post("/orders", json={"sku": "x"}, headers=headers)
    r = await http.post("/orders", json={"sku": "y"}, headers=headers)
    assert r.status_code == 422
    assert (await http.get("/orders/count")).json() == {"count": 1}


async def test_lost_response_still_creates_the_order(http: httpx.AsyncClient) -> None:
    r = await http.post("/orders?lose_first_n=1", json={"sku": "x"})
    assert r.status_code == 503
    assert (await http.get("/orders/count")).json() == {"count": 1}


async def test_outage_by_duration(http: httpx.AsyncClient, clock: FakeClock) -> None:
    r = await http.post("/admin/outage", json={"duration_s": 5})
    assert r.json() == {"starts_in_s": 0.0, "ends_in_s": 5.0}
    assert (await http.get("/ok")).status_code == 503
    assert (await http.get("/fail-then-ok?n=0")).status_code == 503
    assert (await http.get("/admin/stats")).json()["outage_active"] is True
    clock.advance(5)
    assert (await http.get("/ok")).status_code == 200
    assert (await http.get("/admin/stats")).json()["by_status"] == {"200": 1, "503": 2}


async def test_outage_until_epoch_and_delayed_start(clock: FakeClock) -> None:
    app = create_app(clock=clock, wall_time=lambda: 1_000.0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
        r = await c.post("/admin/outage", json={"until_epoch_ms": 1_004_000, "start_in_s": 1})
        assert r.json() == {"starts_in_s": 1.0, "ends_in_s": 4.0}
        assert (await c.get("/ok")).status_code == 200
        clock.advance(1)
        assert (await c.get("/ok")).status_code == 503
        clock.advance(3)
        assert (await c.get("/ok")).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"duration_s": 1, "until_epoch_ms": 5},
        {"duration_s": -1},
        {"duration_s": 1, "start_in_s": -1},
    ],
)
async def test_outage_rejects_bad_bodies(http: httpx.AsyncClient, body: dict[str, float]) -> None:
    assert (await http.post("/admin/outage", json=body)).status_code == 422


async def test_reset_ends_outage(http: httpx.AsyncClient) -> None:
    await http.post("/admin/outage", json={"duration_s": 60})
    await http.post("/admin/reset")
    assert (await http.get("/ok")).status_code == 200


async def test_timeline_buckets_requests(http: httpx.AsyncClient, clock: FakeClock) -> None:
    await http.get("/ok")
    await http.get("/status/503")
    clock.advance(0.6)
    await http.get("/ok")
    body = (await http.get("/admin/timeline", params={"bucket_ms": 250})).json()
    assert body["bucket_ms"] == 250
    assert body["buckets"] == [
        {"t": 0.0, "total": 2, "by_status": {"200": 1, "503": 1}},
        {"t": 0.25, "total": 0, "by_status": {}},
        {"t": 0.5, "total": 1, "by_status": {"200": 1}},
    ]
    assert (await http.get("/admin/timeline", params={"bucket_ms": 0})).status_code == 400


async def test_timeline_is_bounded_and_counts_drops(clock: FakeClock) -> None:
    app = create_app(clock=clock, max_timeline=3)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m") as c:
        for _ in range(5):
            await c.get("/ok")
            clock.advance(1.0)
        stats = (await c.get("/admin/stats")).json()
        buckets = (await c.get("/admin/timeline", params={"bucket_ms": 1000})).json()["buckets"]
    assert stats["total"] == 5  # totals are exact
    assert stats["timeline_dropped"] == 2
    assert [b["total"] for b in buckets] == [0, 0, 1, 1, 1]  # only the newest 3 kept


async def test_slow_outage_holds_requests_before_failing(
    http: httpx.AsyncClient, clock: FakeClock
) -> None:
    await http.post("/admin/outage", json={"duration_s": 5, "mode": "slow", "slow_delay_s": 1.5})
    r = await http.get("/ok")
    assert r.status_code == 503
    assert clock.sleeps == [1.5]
    clock.advance(5)
    assert (await http.get("/ok")).status_code == 200
    assert clock.sleeps == [1.5]  # no delay once the outage is over


async def test_fast_outage_after_slow_one_has_no_delay(
    http: httpx.AsyncClient, clock: FakeClock
) -> None:
    await http.post("/admin/outage", json={"duration_s": 5, "mode": "slow"})
    await http.post("/admin/outage", json={"duration_s": 5})
    await http.get("/ok")
    assert clock.sleeps == []


async def test_outage_rejects_negative_slow_delay(http: httpx.AsyncClient) -> None:
    body = {"duration_s": 5, "mode": "slow", "slow_delay_s": -1}
    assert (await http.post("/admin/outage", json=body)).status_code == 422


async def test_timeline_records_arrival_time_not_completion(
    http: httpx.AsyncClient, clock: FakeClock
) -> None:
    # A request held by a slow outage belongs to the bucket it arrived in.
    # Recording at completion shifted every held request by the delay, which
    # pushed load out of the outage window in the slow-outage experiment.
    await http.post("/admin/outage", json={"duration_s": 5, "mode": "slow", "slow_delay_s": 1.0})
    assert (await http.get("/ok")).status_code == 503
    assert clock.now() == pytest.approx(1.0)
    await http.get("/slow", params={"delay": 0.0})  # arrives at t=1, held again
    buckets = (await http.get("/admin/timeline", params={"bucket_ms": 1000})).json()["buckets"]
    assert [b["total"] for b in buckets] == [1, 1]


async def test_partial_outage_fails_about_the_requested_share(http: httpx.AsyncClient) -> None:
    await http.post("/admin/outage", json={"duration_s": 5, "failure_rate": 0.6})
    statuses = [(await http.get("/ok")).status_code for _ in range(500)]
    assert set(statuses) == {200, 503}
    assert 0.5 < statuses.count(503) / 500 < 0.7


async def test_partial_outage_is_reproducible_after_reset(http: httpx.AsyncClient) -> None:
    async def run() -> list[int]:
        await http.post("/admin/reset")
        await http.post("/admin/outage", json={"duration_s": 5, "failure_rate": 0.5})
        return [(await http.get("/ok")).status_code for _ in range(50)]

    assert await run() == await run()


@pytest.mark.parametrize("rate", [0.0, -0.1, 1.5])
async def test_outage_rejects_failure_rate_outside_0_to_1(
    http: httpx.AsyncClient, rate: float
) -> None:
    body = {"duration_s": 5, "failure_rate": rate}
    assert (await http.post("/admin/outage", json=body)).status_code == 422
