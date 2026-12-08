"""Circuit breaker: stop calling a dependency that keeps failing, then probe it.

Self-contained: the mock server runs in-process, so no server is needed.

    python -m examples.circuit_breaker    # from the repository root

The server fails every request for 1.5 s. The breaker opens after 3 failed
attempts and then refuses calls locally (CircuitOpen, nothing sent) for its
0.5 s cool-off. After that it lets one probe through: a failed probe reopens
it (so that call also ends in CircuitOpen, but "sent 1"), and a successful
one closes it.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import httpx

from mock_server import create_app
from resilab import (
    CircuitBreaker,
    CircuitOpen,
    ResilabError,
    ResilientClient,
    RetryPolicy,
    attempt_history,
)
from resilab.clock import Clock, RealClock


async def main(clock: Clock | None = None, verbose: bool = True) -> dict[str, int]:
    """Run 15 calls, 0.2 s apart, through a 1.5 s outage. Returns outcome counts."""
    clock = clock or RealClock()
    app = create_app(clock=clock)
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=0.5, clock=clock)
    transport = httpx.ASGITransport(app=app)
    outcomes: Counter[str] = Counter()
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://mock") as http,
        ResilientClient(
            client=http,
            policy=RetryPolicy(max_attempts=2, base_delay=0.05),
            deadline=1.0,
            circuit_breaker=breaker,
            clock=clock,
        ) as client,
    ):
        await http.post("/admin/outage", json={"duration_s": 1.5})
        start = clock.now()
        for _ in range(15):
            t = clock.now() - start
            try:
                response = await client.get("/ok")
                outcome, sent = str(response.status_code), len(attempt_history(response))
            except CircuitOpen as exc:
                outcome, sent = f"CircuitOpen (retry in {exc.retry_in:.2f} s)", len(exc.history)
            except ResilabError as exc:
                outcome, sent = type(exc).__name__, exc.attempts
            outcomes[outcome.split()[0]] += 1
            if verbose:
                print(f"t={t:4.2f} s  sent {sent}  {outcome:30s} breaker: {breaker.state}")
            await clock.sleep(0.2)
        server_requests = (await http.get("/admin/stats")).json()["total"]
    outcomes["server_requests"] = server_requests
    if verbose:
        print(f"\n15 calls, {server_requests} requests reached the server.")
    return dict(outcomes)


if __name__ == "__main__":
    asyncio.run(main())
