"""Deterministic mock API for exercising resilient clients.

Build a fresh app per test or per run with :func:`create_app`. All mutable
state lives in a :class:`ServerState` on ``app.state.server``; pass a
``resilab.FakeClock`` as ``clock`` to drive server time from tests.

Run it for real with::

    uvicorn mock_server.app:app --port 8000
"""

from __future__ import annotations

import math
import random
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, model_validator

from resilab.clock import Clock, RealClock
from resilab.ratelimit import TokenBucket

ADMIN_PREFIX = "/admin"


class OutageRequest(BaseModel):
    """Start an outage. Give exactly one of ``until_epoch_ms`` or ``duration_s``.

    ``start_in_s`` delays the start, so a run can schedule its outage window
    precisely on the server's clock instead of racing a later admin call.
    """

    until_epoch_ms: float | None = None
    duration_s: float | None = None
    start_in_s: float = 0.0
    # "fast": answer 503 at once. "slow": hold each request for ``slow_delay_s``
    # first, like a service that is overloaded rather than cleanly down.
    mode: Literal["fast", "slow"] = "fast"
    slow_delay_s: float = 1.0
    # Share of requests that fail during the window; the rest are served
    # normally. Below 1 this is a partial (intermittent) outage.
    failure_rate: float = 1.0

    @model_validator(mode="after")
    def _one_end(self) -> OutageRequest:
        if (self.until_epoch_ms is None) == (self.duration_s is None):
            raise ValueError("give exactly one of until_epoch_ms or duration_s")
        if self.slow_delay_s < 0:
            raise ValueError("slow_delay_s must be >= 0")
        if not 0 < self.failure_rate <= 1:
            raise ValueError("failure_rate must be in (0, 1]")
        if self.start_in_s < 0 or (self.duration_s is not None and self.duration_s < 0):
            raise ValueError("times must be >= 0")
        return self


class ServerState:
    """Everything the scenarios remember between requests."""

    def __init__(
        self,
        seed: int,
        clock: Clock,
        wall_time: Callable[[], float],
        limited_rate: float,
        limited_capacity: float,
        max_timeline: int,
    ) -> None:
        self.seed = seed
        self.max_timeline = max_timeline
        self.limited_rate = limited_rate
        self.limited_capacity = limited_capacity
        self.clock = clock
        self.wall_time = wall_time
        self.reset()

    def reset(self) -> None:
        self.started_at = self.clock.now()
        self.by_status: Counter[int] = Counter()
        # Bounded: a long-running server would otherwise grow without limit.
        # The oldest entries are dropped first and counted in stats().
        self.timeline: deque[tuple[float, int]] = deque(maxlen=self.max_timeline)
        self.timeline_dropped = 0
        self.rng = random.Random(self.seed)
        self.flaky_rngs: dict[int, random.Random] = {}
        self.fail_counts: Counter[str] = Counter()
        self.outage: tuple[float, float] | None = None  # [start, end) on self.clock
        self.outage_delay = 0.0  # seconds each request is held during a slow outage
        self.outage_failure_rate = 1.0
        # Separate from self.rng so a partial outage does not shift /flaky's sequence.
        self.outage_rng = random.Random(self.seed + 1)
        self.orders: dict[int, dict[str, Any]] = {}
        self.idempotency: dict[str, tuple[bytes, int]] = {}
        self.lost_responses: Counter[str] = Counter()
        self.limiter = TokenBucket(self.limited_rate, self.limited_capacity, clock=self.clock)

    def record(self, status: int, arrived_at: float) -> None:
        """Count a finished request in the bucket of its *arrival* time.

        A request held by a slow outage (or /slow) completes later than it
        arrived; stamping it at completion would shift load out of the window
        that caused it.
        """
        self.by_status[status] += 1
        if len(self.timeline) == self.max_timeline:
            self.timeline_dropped += 1
        self.timeline.append((arrived_at - self.started_at, status))

    def in_outage(self) -> bool:
        if self.outage is None:
            return False
        start, end = self.outage
        return start <= self.clock.now() < end

    def stats(self) -> dict[str, Any]:
        return {
            "total": sum(self.by_status.values()),
            "by_status": {str(k): v for k, v in sorted(self.by_status.items())},
            "outage_active": self.in_outage(),
            "timeline_dropped": self.timeline_dropped,
        }

    def timeline_buckets(self, bucket_s: float) -> list[dict[str, Any]]:
        buckets: dict[int, Counter[int]] = {}
        for t, status in self.timeline:
            buckets.setdefault(int(t // bucket_s), Counter())[status] += 1
        if not buckets:
            return []
        return [
            {
                "t": round(i * bucket_s, 6),
                "total": sum(buckets.get(i, Counter()).values()),
                "by_status": {str(k): v for k, v in sorted(buckets.get(i, Counter()).items())},
            }
            for i in range(max(buckets) + 1)
        ]


def create_app(
    seed: int = 0,
    clock: Clock | None = None,
    wall_time: Callable[[], float] = time.time,
    limited_rate: float = 5.0,
    limited_capacity: float = 5.0,
    max_timeline: int = 1_000_000,
) -> FastAPI:
    app = FastAPI(title="resilab mock server")
    state = ServerState(
        seed, clock or RealClock(), wall_time, limited_rate, limited_capacity, max_timeline
    )
    app.state.server = state

    @app.middleware("http")
    async def count_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith(ADMIN_PREFIX):
            return await call_next(request)
        arrived_at = state.clock.now()
        if state.in_outage() and (
            state.outage_failure_rate >= 1 or state.outage_rng.random() < state.outage_failure_rate
        ):
            if state.outage_delay > 0:
                await state.clock.sleep(state.outage_delay)
            response: Response = JSONResponse({"error": "outage"}, status_code=503)
        else:
            response = await call_next(request)
        state.record(response.status_code, arrived_at)
        return response

    @app.get("/ok")
    async def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/status/{code}")
    async def status(code: int) -> Response:
        if not 100 <= code <= 599:
            return JSONResponse({"error": "status must be 100-599"}, status_code=400)
        return JSONResponse({"status": code}, status_code=code)

    @app.get("/slow")
    async def slow(delay: float = 0.2) -> dict[str, float]:
        await state.clock.sleep(delay)
        return {"slept": delay}

    @app.get("/flaky")
    async def flaky(fail_rate: float = 0.5, seed: int | None = None) -> Response:
        """503 with probability ``fail_rate``.

        Without ``seed`` the server's own seeded RNG is used; with one, each
        seed gets its own reproducible stream.
        """
        if not 0.0 <= fail_rate <= 1.0:
            return JSONResponse({"error": "fail_rate must be in [0, 1]"}, status_code=400)
        rng = state.rng if seed is None else state.flaky_rngs.setdefault(seed, random.Random(seed))
        if rng.random() < fail_rate:
            return JSONResponse({"error": "flaky failure"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/fail-then-ok")
    async def fail_then_ok(n: int = 2, key: str = "default", status: int = 503) -> Response:
        """Fail the first ``n`` calls for ``key`` with ``status``, then succeed."""
        state.fail_counts[key] += 1
        call = state.fail_counts[key]
        if call <= n:
            return JSONResponse({"call": call, "error": "not yet"}, status_code=status)
        return JSONResponse({"call": call, "status": "ok"})

    @app.get("/limited")
    async def limited() -> Response:
        """Server-side token bucket: 429 with an integer ``Retry-After`` when empty."""
        if state.limiter.try_acquire():
            return JSONResponse({"status": "ok"})
        retry_after = max(1, math.ceil(state.limiter.wait_time()))
        return JSONResponse(
            {"error": "rate limited"},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    @app.post("/orders")
    async def create_order(request: Request, lose_first_n: int = 0) -> Response:
        """Create an order; de-duplicate by ``Idempotency-Key``.

        A repeated key with the same body replays the original order (same id,
        ``Idempotent-Replayed: true``) without creating another. The same key
        with a different body is a client bug: 422.

        ``lose_first_n`` simulates the dangerous failure: the order *is*
        created, but the first N responses for that key (or for key-less
        requests) are replaced by a 503, as if the response were lost.
        """
        body = await request.body()
        key = request.headers.get("Idempotency-Key")
        replayed = False
        if key is not None and key in state.idempotency:
            seen_body, order_id = state.idempotency[key]
            if seen_body != body:
                return JSONResponse(
                    {"error": "Idempotency-Key reused with a different body"}, status_code=422
                )
            replayed = True
        else:
            order_id = len(state.orders) + 1
            state.orders[order_id] = {"id": order_id, "body": body.decode(errors="replace")}
            if key is not None:
                state.idempotency[key] = (body, order_id)

        bucket = key or ""
        if state.lost_responses[bucket] < lose_first_n:
            state.lost_responses[bucket] += 1
            return JSONResponse({"error": "response lost after commit"}, status_code=503)
        headers = {"Idempotent-Replayed": "true"} if replayed else {}
        return JSONResponse({"id": order_id}, status_code=201, headers=headers)

    @app.get("/orders/count")
    async def order_count() -> dict[str, int]:
        return {"count": len(state.orders)}

    @app.get("/admin/stats")
    async def stats() -> dict[str, Any]:
        return state.stats()

    @app.get("/admin/timeline")
    async def timeline(bucket_ms: int = 250) -> Response:
        """Requests received per time bucket since the last reset."""
        if bucket_ms <= 0:
            return JSONResponse({"error": "bucket_ms must be > 0"}, status_code=400)
        return JSONResponse(
            {"bucket_ms": bucket_ms, "buckets": state.timeline_buckets(bucket_ms / 1000)}
        )

    @app.post("/admin/outage")
    async def outage(body: OutageRequest) -> dict[str, float]:
        """Non-admin endpoints return 503 during the window (after a delay if slow).

        With ``failure_rate`` below 1, only that share of requests fails.
        """
        now = state.clock.now()
        start = now + body.start_in_s
        if body.duration_s is not None:
            end = start + body.duration_s
        else:
            assert body.until_epoch_ms is not None
            end = now + (body.until_epoch_ms / 1000 - state.wall_time())
        state.outage = (start, end)
        state.outage_delay = body.slow_delay_s if body.mode == "slow" else 0.0
        state.outage_failure_rate = body.failure_rate
        return {"starts_in_s": start - now, "ends_in_s": end - now}

    @app.post("/admin/reset")
    async def reset() -> dict[str, str]:
        state.reset()
        return {"status": "reset"}

    return app


app = create_app()
