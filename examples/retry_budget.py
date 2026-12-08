"""Retry budget: cap how much extra load retries add when everything is failing.

Self-contained: the mock server runs in-process, so no server is needed.

    python -m examples.retry_budget    # from the repository root

The server fails every request. 40 calls, each allowed 4 attempts, are made
twice: once with no budget (every call retries 3 times) and once with a budget
of 20% of calls plus 3 retries per 10 s window. With the budget, calls make
one attempt and give up once the budget is spent: 40 first attempts plus
3 + 0.2 * 40 = 11 retries, 51 requests instead of 160.
"""

from __future__ import annotations

import asyncio

import httpx

from mock_server import create_app
from resilab import ResilientClient, RetryBudget, RetryPolicy
from resilab.clock import Clock, RealClock

CALLS = 40


async def run(budget: RetryBudget | None, clock: Clock) -> int:
    """Make CALLS calls against an always-failing server; return the server's request count."""
    app = create_app(clock=clock)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock") as http,
        ResilientClient(
            client=http,
            policy=RetryPolicy(max_attempts=4, base_delay=0.01, max_delay=0.05),
            retry_budget=budget,
            clock=clock,
        ) as client,
    ):
        await http.post("/admin/outage", json={"duration_s": 3600})
        for _ in range(CALLS):
            await client.get("/ok")  # returns the last 503 once attempts or budget run out
            await clock.sleep(0.02)
        server_requests: int = (await http.get("/admin/stats")).json()["total"]
    return server_requests


async def main(clock: Clock | None = None, verbose: bool = True) -> dict[str, int]:
    clock = clock or RealClock()
    without = await run(None, clock)
    budget = RetryBudget(ratio=0.2, min_retries=3, window=10.0, clock=clock)
    with_budget = await run(budget, clock)
    if verbose:
        print(f"{CALLS} calls to a failing server, up to 4 attempts each")
        print(f"  no budget:              {without:4d} requests reached the server")
        print(f"  budget 20% of calls + 3: {with_budget:4d} requests reached the server")
    return {"without_budget": without, "with_budget": with_budget}


if __name__ == "__main__":
    asyncio.run(main())
