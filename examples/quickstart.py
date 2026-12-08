"""resilab quickstart. Start the mock server first:

    uvicorn mock_server.app:app --port 8000

then run:  python examples/quickstart.py
"""

import asyncio
import uuid

from resilab import ResilientClient, RetryPolicy, TokenBucket, attempt_history


async def main() -> None:
    async with ResilientClient(
        base_url="http://127.0.0.1:8000",
        policy=RetryPolicy(max_attempts=5, base_delay=0.1, max_delay=2.0),
        attempt_timeout=2.0,
        deadline=10.0,
        rate_limiter=TokenBucket(rate=20, capacity=5),
        on_event=lambda e: print(
            f"  attempt {e.attempt}: {e.status or e.exception_type} -> {e.decision} ({e.reason})"
        ),
    ) as client:
        print("GET /fail-then-ok (fails twice, then succeeds)")
        r = await client.get("/fail-then-ok", params={"n": 2, "key": uuid.uuid4().hex})
        print(f"  => {r.status_code} after {len(attempt_history(r))} attempts\n")

        print("POST /orders with an Idempotency-Key; the first response is lost")
        r = await client.post(
            "/orders?lose_first_n=1",
            json={"sku": "book"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        count = (await client.get("/orders/count")).json()["count"]
        print(f"  => {r.status_code} {r.json()}, orders on server: {count}")


if __name__ == "__main__":
    asyncio.run(main())
