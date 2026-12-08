# API Resilience Lab

**`resilab`**: an async HTTP client for Python (built on httpx) that retries safely, plus a failure-injecting mock server and a measured outage experiment that shows what bad retries do to a struggling service.

## The problem

API clients usually fail badly when a service is slow, rate-limited or down. A naive client:

- retries instantly, so a failing server gets *more* traffic exactly when it can handle *less*;
- retries in lockstep: thousands of clients that failed at the same moment come back at the same moment (a thundering herd), in synchronized waves;
- ignores `Retry-After`, the server's own request to back off;
- retries `POST`s, which can create a second order or a second charge when only the *response* was lost;
- has no overall deadline, so a caller can wait through attempt after attempt long after the result stopped being useful.

During an outage, enough clients like that turn a short failure into a long one: the retry storm keeps the service overloaded after the original cause is gone.

## Features

- **Per-attempt timeout plus an overall deadline.** The deadline caps total wall time, sleeps included. Each attempt's timeout is `min(attempt_timeout, remaining)`, and each attempt is also wrapped in a hard timeout, because httpx applies its timeout per phase (connect, write, read).
- **Bounded retries with exponential backoff** and `full` (default), `equal` or `none` jitter.
- **Correct retry classification.** 408/425/429/500/502/503/504 and connection-level errors or timeouts are retried. Other 4xx and unrelated exceptions are not.
- **Idempotency safety.** GET, HEAD, OPTIONS, PUT and DELETE are retried. POST and PATCH are retried only with an `Idempotency-Key` header.
- **`Retry-After`** in delay-seconds and HTTP-date forms, clamped to `max_retry_after`. If the wait does not fit in the remaining deadline, the client fails *now* with `DeadlineExceeded` instead of sleeping only to fail.
- **Client-side token bucket.** Every attempt takes a token, retries included.
- **Injectable clock and RNG.** The test suite never sleeps for real and asserts exact backoff sequences.
- **Structured per-attempt events** (`AttemptEvent`) passed to a callback and logged on the `resilab` logger at DEBUG.

## Architecture

```mermaid
flowchart LR
    caller([caller]) --> RC[ResilientClient]
    RC -->|1. acquire token| TB[TokenBucket]
    RC -->|2. send, bounded by deadline| HX[httpx.AsyncClient]
    HX --> MS[(mock server / real API)]
    MS --> HX --> RC
    RC -->|3. classify + backoff + Retry-After| RP[RetryPolicy]
    RC -->|AttemptEvent| EV[on_event callback]
    RC -->|DEBUG log| LG[logging: resilab]
    CL[Clock: Real or Fake] -.-> RC
    CL -.-> TB
```

| Module | Role |
|---|---|
| `resilab/client.py` | `ResilientClient`: the retry loop, deadline, idempotency gate, Retry-After, events |
| `resilab/policy.py` | `RetryPolicy` (frozen dataclass): backoff and jitter, what is retryable |
| `resilab/retry_after.py` | `parse_retry_after`: seconds or HTTP-date to a delay, or `None` |
| `resilab/ratelimit.py` | `TokenBucket`: continuous refill, FIFO `asyncio.Lock`, `max_wait` |
| `resilab/clock.py` | `Clock` protocol, `RealClock`, `FakeClock` |
| `resilab/events.py`, `errors.py` | `AttemptEvent`; `DeadlineExceeded`, `RetriesExhausted` |
| `mock_server/app.py` | FastAPI app factory with failure scenarios and admin endpoints |
| `experiments/outage.py` | The load experiment |

## Quickstart

Requires Python 3.11 or newer. No Docker, GPU or cloud resources.

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -e ".[dev]"
```

```bash
ruff check . && pytest -q
```

Run the example against the mock server (two terminals):

```bash
uvicorn mock_server.app:app --port 8000
```

```bash
python examples/quickstart.py
```

Run the outage experiment (about 5 minutes; it starts its own server):

```bash
python -m experiments.outage --repeats 3
```

## Usage

```python
import asyncio
from resilab import (
    DeadlineExceeded,
    ResilientClient,
    RetriesExhausted,
    RetryPolicy,
    TokenBucket,
    attempt_history,
)


async def main() -> None:
    async with ResilientClient(
        base_url="https://api.example.com",
        policy=RetryPolicy(max_attempts=4, base_delay=0.1, max_delay=5.0, jitter="full"),
        attempt_timeout=2.0,  # per attempt
        deadline=10.0,  # whole call, sleeps included
        rate_limiter=TokenBucket(rate=20, capacity=5),
        on_event=lambda e: print(e.attempt, e.status, e.decision, e.delay, e.reason),
    ) as client:
        try:
            r = await client.get("/things/42")
            r2 = await client.post(
                "/orders", json={"sku": "a"}, headers={"Idempotency-Key": "order-7f3a"}
            )
        except DeadlineExceeded as e:  # also a TimeoutError
            print("gave up in time", e.history)
        except RetriesExhausted as e:  # transport errors on every attempt
            print("unreachable", e.__cause__)
        else:
            print(r.status_code, len(attempt_history(r)), "attempts")


asyncio.run(main())
```

What `request()` does with each outcome:

| Outcome | Result |
|---|---|
| success or non-retryable status (e.g. 404) | the response, unchanged. resilab does not call `raise_for_status` |
| retryable status, attempts used up | the **last response**, with history in `response.extensions["resilab.attempts"]` (`attempt_history(r)`) |
| retryable transport error, attempts used up | `RetriesExhausted`, chained to the last error, with `.history` |
| POST/PATCH without `Idempotency-Key` and a retryable failure | no retry: the response (status) or `RetriesExhausted` (transport error) after 1 attempt |
| the next delay or `Retry-After` will not fit in the deadline, or the deadline expires mid-attempt | `DeadlineExceeded` (a `TimeoutError`), raised before sleeping |
| any other exception | re-raised unchanged |

## Design decisions

**Full jitter over equal jitter.** With full jitter the delay after attempt *n* is `uniform(0, min(cap, base·2^(n-1)))`. Clients that failed together spread over the whole window instead of landing in the same instant. Equal jitter (`cap/2 + uniform(0, cap/2)`) keeps a guaranteed minimum wait, but it spreads clients over only half the window. In the AWS Architecture Blog analysis ("Exponential Backoff and Jitter", 2015), full jitter did less total work than equal jitter for similar completion time. Both are implemented (`jitter="full" | "equal" | "none"`), so the trade-off can be measured.

**POST needs an idempotency key.** If a POST times out, the client cannot know whether the server committed it. Retrying a payment or an order then risks doing it twice. With an `Idempotency-Key`, the server can store the first result and replay it, so a retry becomes safe. The mock server implements this (and returns 422 if a key is reused with a different body). `POST /orders?lose_first_n=1` commits the order and then "loses" the response. In the tests, a client with a key ends up with exactly one order, and a client that blindly retries without one creates two.

**At-least-once, not exactly-once.** Retries give *at-least-once* delivery: the request may reach the server more than once. Idempotency keys make the *effect* happen once, but only if the server de-duplicates. Without a key, resilab sends a POST once, so the caller may see a failure (503) for an order that actually exists. That is the honest result: the client cannot know.

**The deadline matters more than `max_attempts`.** The caller cares how long it will wait. Four attempts can take 400 ms or 40 s, depending on timeouts and `Retry-After`. The deadline bounds the total, shrinks each attempt's timeout to what is left, and stops early when the next sleep cannot fit. Retrying past the point where the caller has given up only adds load.

**Retries consume rate-limit tokens.** A retry is a real request with real cost to the server. If retries bypassed the limiter, the client's worst-case request rate during an outage would be `rate × max_attempts`, which is exactly when it should be lowest.

**Retry-After never shortens our backoff.** The delay is `max(backoff, min(retry_after, max_retry_after))`. Decimal seconds (`"1.5"`) are accepted although RFC 9110 specifies integers, because rejecting them would make the client retry *sooner* than asked. Negative values and past dates mean "now". Garbage is ignored and noted in the event reason.

**Exhaustion on a status returns the response.** That keeps the return type a plain `httpx.Response`, so callers keep their status handling. History rides in `response.extensions`.

## Measured results

Command: `python -m experiments.outage --repeats 3`, run 2026-12-08 on Linux x86_64 (Intel Xeon @ 2.30 GHz, 4 logical CPUs), Python 3.12.3. 50 concurrent clients, 20 s per run, server outage from 5 s to 10 s, seed 0, 3 repeats per config. Each client loops `GET /ok` with 80-120 ms think time. Full table: [`experiments/results/results.md`](experiments/results/results.md); per-run data: `results.json`.

![Server requests per second over time for each retry strategy, with the outage window shaded](experiments/results/chart.png)

Mean of 3 repeats (min-max where repeats differ). Before the outage, every config put about 480-490 requests/s on the server.

| | naive | backoff, no jitter | backoff, full jitter | resilient |
|---|---|---|---|---|
| server requests received | 13,945 (13,746-14,146) | 7,157 | 8,068 | 8,213 |
| retry amplification (server requests / logical call) | **1.84** | 1.07 | 1.12 | 1.13 |
| server requests during the 5 s outage | **6,664** | 551 | 981 | 1,133 |
| peak server req/s during outage | **1,529** | 404 | 569 | 567 |
| calls started during outage / failed | 352 / 313 | 100 / 50 | 178 / 131 | 213 / 166 |
| p95 latency, calls started during outage | 745 ms | 3,131 ms | 2,398 ms | **1,890 ms** |
| first success after the outage ends | 13 ms | 1,346 ms | 4 ms | 7 ms |
| recovery to 90% of baseline success rate | 0 ms | 1,500 ms | 833 ms | 583 ms |

Configs: **naive** = fixed 10 ms delay, no jitter, up to 20 attempts, no deadline. **backoff** = exponential from 0.1 s doubling (cap 5 s), 6 attempts, no deadline, with `jitter="none"` or `"full"`. **resilient** = the full-jitter backoff plus a 2 s deadline and a 15 req/s (burst 5) token bucket per client.

What the numbers show:

- **Naive retries roughly triple the load on a server that is already failing.** It received about 1,500 req/s during the outage against a ~485 req/s baseline, and 6,664 requests in 5 s, 6-12x what the backoff configs sent. Here the outage was a switch, so naive recovered instantly. In a real overload, that extra load is what keeps the service down.
- **Without jitter, retries come in synchronized waves.** In the chart, the no-jitter series is near zero, then spikes together around 6.5 s and 8.3 s. After the outage ends, it goes silent for about 1.3 s because every client is asleep in the same 1.6 s backoff step. Its first success came 1,346 ms after the outage ended, against 4 ms with full jitter.
- **Jitter is not free.** No-jitter sent the *fewest* requests during the outage (551 vs 981), because its clients spent more time asleep together. Full jitter spreads retries evenly, so some always arrive early. The gain is faster recovery (833 ms vs 1,500 ms to baseline) and no synchronized bursts, not lower total load.
- **The deadline trades failures for bounded waiting.** Adding a 2 s deadline cut p95 latency for outage-time calls from 2,398 ms to 1,890 ms, but more of them failed (166 vs 131). That is the intended trade: the caller gets a fast answer it can act on.
- **The token bucket did not bind in this workload.** Each client's normal rate (~10 req/s) is below the bucket's 15 req/s, and backoff already spaces retries. It is a safety cap for misconfiguration or tight loops, and this experiment does not demonstrate its effect.
- **The deadline is enforced to within event-loop lag.** The slowest resilient call took 2,016-2,046 ms against a 2,000 ms deadline: 50 clients and the server share 4 CPUs, so a cancelled task resumes a few ms late.

Caveats: client and server run on one machine over localhost, so there is no network latency or variance and they compete for CPU. The server answers outage 503s from middleware almost for free, whereas a real failing service is usually slower and more expensive per request. With 50 clients and 80-120 ms think time, clients' failures are only loosely synchronized. A real incident (a load-balancer flip, a deploy) synchronizes them more, which would make the no-jitter waves larger. These numbers show relative behavior, not production capacity.

## Testing approach

- **`FakeClock`** advances instantly and records every sleep, so a test asserts the *exact* jittered delays for a seeded RNG, and that a `Retry-After` beyond the deadline produces *no* sleep at all.
- **`httpx.MockTransport`** scripts responses and exceptions per attempt (`tests/conftest.py`), and covers 503→503→200, 4xx, POST with and without a key, timeouts, `ValueError` from an event hook, and so on.
- **Property-style deadline test**: 200 seeds of a slow, flaky simulated server confirm that total fake time never exceeds the deadline.
- **Token bucket** tests check burst, exact refill waits, refill capped at capacity, and that concurrent acquirers never get more than `capacity + rate·t` tokens by time `t`.
- **Integration**: the real FastAPI app runs in-process through `httpx.ASGITransport`, with client and server sharing one `FakeClock`, so server rate limiting and outages also run on fake time.
- One unit test uses real time (~50 ms) to prove the deadline cuts a hung attempt.

Current suite: **399 tests, all passing in about 1-2 s** (`pytest -q`, Python 3.12.3 and 3.11.18). `pytest --cov` reports 97% line+branch coverage of `resilab` and `mock_server` combined, measured on 2026-12-08. No coverage threshold is enforced.

## Limitations

- Single process: the `TokenBucket` is in-memory and per event loop, not a distributed limiter.
- No circuit breaker or retry budget. Under a long outage, clients still send `max_attempts` per call. Jitter and the deadline bound when those attempts happen, not whether they happen.
- Retries rebuild the request from its arguments. Streaming (generator) request bodies cannot be replayed.
- The experiment runs client and server on one machine over localhost, so there is no network variance and the two share CPU (see caveats above).
- The deadline is enforced by the event loop, so a busy loop can overshoot it by a few ms (up to 46 ms observed in the experiment).
- `AttemptEvent.url` and the DEBUG log line carry the full URL, query string included. Do not put secrets in query parameters, or filter them in your `on_event` callback.
- The mock server is a local test tool: its `/admin/*` endpoints are unauthenticated and its in-memory state grows with every request until `/admin/reset`. Bind it to localhost only.
- `Retry-After` HTTP-dates are compared with the local wall clock, so clock skew between client and server shifts the wait.

## Future work

- Circuit breaker (closed / open / half-open) on the injectable clock, then re-run the experiment.
- Retry budget: cap retries as a fraction of recent requests (as in Finagle and gRPC).
- Distributed rate limiting (e.g. a Redis token bucket), which trades accuracy for coordination cost.
- Experiment across two machines with injected network latency.

## License

MIT. See [LICENSE](LICENSE).
