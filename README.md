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
- **Circuit breaker** (closed / open / half-open): after repeated 5xx or transport failures, calls fail fast with `CircuitOpen` without touching the network. Use one per client (`CircuitBreaker`) or one per host (`HostCircuitBreakers`). By default it opens on consecutive failures; `failure_rate_threshold=` also opens it when the share of failures in a sliding window gets too high, which catches intermittent errors that rarely line up consecutively (see the intermittent-outage run for what that costs).
- **Retry budget**: retries are capped at a fraction of recent calls over a sliding window.
- **Injectable clock and RNG.** The test suite never sleeps for real and asserts exact backoff sequences.
- **Structured per-attempt events** (`AttemptEvent`) passed to a callback and logged on the `resilab` logger at DEBUG.

## Architecture

```mermaid
flowchart LR
    caller([caller]) --> RC[ResilientClient]
    RC -->|0. breaker open?| CB[CircuitBreaker]
    RC -->|1. acquire token| TB[TokenBucket]
    RC -->|2. send, bounded by deadline| HX[httpx.AsyncClient]
    HX --> MS[(mock server / real API)]
    MS --> HX --> RC
    RC -->|3. classify + backoff + Retry-After| RP[RetryPolicy]
    RC -->|4. budget left?| RB[RetryBudget]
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
| `resilab/breaker.py`, `budget.py` | `CircuitBreaker`, `HostCircuitBreakers` (per host, LRU-bounded), `RetryBudget` |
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

Two more examples run the mock server in-process, so they need no second terminal. Each takes about 3 s:

```bash
python -m examples.circuit_breaker   # fails fast during an outage, probes, recovers
```

```bash
python -m examples.retry_budget      # 160 vs 51 requests to a failing server
```

Run the outage experiment (about 8 minutes for 7 configs x 3 repeats; it starts its own server):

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

A breaker that also opens on intermittent failures (here: half of the last 10 s of calls, once there are at least 20):

```python
from resilab import CircuitBreaker

breaker = CircuitBreaker(
    failure_threshold=5,  # 5 failures in a row opens it, as before
    recovery_timeout=5.0,
    failure_rate_threshold=0.5,
    minimum_calls=20,
    window=10.0,
)
client = ResilientClient(base_url="https://api.example.com", circuit_breaker=breaker)
```

What `request()` does with each outcome:

| Outcome | Result |
|---|---|
| success or non-retryable status (e.g. 404) | the response, unchanged. resilab does not call `raise_for_status` |
| retryable status, attempts used up | the **last response**, with history in `response.extensions["resilab.attempts"]` (`attempt_history(r)`) |
| retryable transport error, attempts used up | `RetriesExhausted`, chained to the last error, with `.history` |
| POST/PATCH without `Idempotency-Key` and a retryable failure | no retry: the response (status) or `RetriesExhausted` (transport error) after 1 attempt |
| the next delay or `Retry-After` will not fit in the deadline, or the deadline expires mid-attempt | `DeadlineExceeded` (a `TimeoutError`), raised before sleeping |
| circuit breaker open (`circuit_breaker=`), before an attempt or once an attempt trips it | `CircuitOpen` with `retry_in`, without sending (or sleeping) |
| retry budget spent (`retry_budget=`) | as if attempts had run out: last response, or `RetriesExhausted` |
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

Command: `python -m experiments.outage --repeats 3`, run 2026-12-08 (after the `TokenBucket` fix described below) on Linux x86_64 (Intel Xeon @ 2.30 GHz, 4 logical CPUs), Python 3.12.3. 50 concurrent clients, 20 s per run, server outage from 5 s to 10 s, seed 0, 3 repeats per config. Each client loops `GET /ok` with 80-120 ms think time, so the workload is *closed-loop*: a client sends its next call when the previous one ends. Full table: [`experiments/results/results.md`](experiments/results/results.md); per-run data: `results.json`.

![Server requests per second over time for each retry strategy, with the outage window shaded](experiments/results/chart.png)

Mean of 3 repeats. Before the outage, every config put about 477-491 requests/s on the server.

| | naive | backoff, no jitter | backoff, full jitter | resilient | + breaker | + budget | + breaker + budget |
|---|---|---|---|---|---|---|---|
| server requests during the 5 s outage | **7,572** | 552 | 984 | 1,136 | **425** | 1,691 | **425** |
| peak server req/s during outage | **1,647** | 408 | 585 | 575 | 573 | 581 | 579 |
| retry amplification (server requests / logical call) | 1.94 | 1.07 | 1.12 | 1.13 | 0.80 | 1.10 | 0.80 |
| calls started during outage / failed | 399 / 355 | 100 / 50 | 179 / 131 | 213 / 166 | 2,111 / 2,111 | 895 / 891 | 2,113 / 2,113 |
| p95 latency, calls started during outage | 634 ms | 3,119 ms | 2,392 ms | 1,888 ms | **2 ms** | 1,287 ms | **1 ms** |
| first success after the outage ends | 11 ms | 1,329 ms | 6 ms | 6 ms | 39 ms | 7 ms | 26 ms |
| recovery to 90% of baseline success rate | 0 ms | 1,500 ms | 750 ms | 583 ms | 917 ms | 0 ms | 917 ms |

Configs:
- **naive**: fixed 10 ms delay, up to 20 attempts, no deadline.
- **backoff**: exponential from 0.1 s doubling (cap 5 s), 6 attempts, no deadline, with `jitter="none"` or `"full"`.
- **resilient**: the full-jitter backoff plus a 2 s deadline and a 15 req/s (burst 5) token bucket per client.
- **+ breaker**: resilient plus a circuit breaker per client that opens after 5 consecutive failures, with a 1 s cool-off.
- **+ budget**: resilient plus a retry budget per client of 20% of calls + 3, over a 10 s window.
- **+ breaker + budget**: resilient plus both of the above.

What the numbers show:

- **Naive retries roughly triple the load on a server that is already failing.** It received about 1,650 req/s at peak during the outage against a ~490 req/s baseline: 7,572 requests in 5 s, 7-14x what the backoff configs sent. Here the outage was a switch, so naive recovered instantly. In a real overload, that extra load is what keeps the service down.
- **Without jitter, retries come in synchronized waves.** The no-jitter series is near zero, then spikes together around 6.5 s and 8.3 s. After the outage ends, it goes silent for about 1.3 s because every client is asleep in the same 1.6 s backoff step. Its first success came 1,329 ms after the outage ended, against 6 ms with full jitter.
- **Jitter is not free.** No-jitter sent the *fewest* requests during the outage (552 vs 984), because its clients spent more time asleep together. The gain from full jitter is faster recovery (750 ms vs 1,500 ms) and no synchronized bursts, not lower total load.
- **The deadline trades failures for bounded waiting.** A 2 s deadline cut p95 latency for outage-time calls from 2,392 ms to 1,888 ms, but more of them failed (166 vs 131).
- **The circuit breaker cut outage load by 63%** (425 vs 1,136 requests) and turned 2 s waits into 2 ms failures. The cost is slower recovery: 917 ms vs 583 ms, because each client waits out its 1 s cool-off before probing. Amplification drops below 1 because refused calls count as calls but send nothing.
- **The retry budget made outage load *worse* in this workload** (1,691 vs 1,136 requests). Once a client's budget is spent, each call makes one attempt and gives up immediately. Because the loop is closed, the client then sends its next call sooner, and fresh first attempts are not limited by the budget. The chart shows load climbing back to ~500 req/s from about 7.5 s into the outage. A budget limits *retries*, not *calls*. It pays off with open-loop traffic (independent users whose arrival rate does not depend on how fast calls fail): see the open-loop run below. Adding a breaker on top hides the problem: the combined config matched the breaker alone (425 requests), because an open breaker refuses calls before the budget is consulted.
- **The token bucket did not bind in this workload.** Each client's normal rate (~10 req/s) is below the bucket's 15 req/s, and backoff already spaces retries, so this experiment does not demonstrate its effect.
- **The deadline is enforced to within event-loop lag.** Across the 2 s-deadline configs, the slowest call took up to 2,001 ms in this run (2,046 ms in an earlier run; 2,086 ms in the open-loop run, where each client has up to 20 calls in flight): 50 clients and the server share 4 CPUs, so a cancelled task resumes a few ms late.

### Open-loop workload

The run above is closed-loop. Real users arrive whether or not earlier calls failed, so I added an open-loop mode: each client issues calls as a Poisson process at 7 calls/s (about the closed loop's rate), with at most 20 calls in flight per client. Arrivals beyond that cap are *shed*: recorded as failed and never sent. Command: `python -m experiments.outage --repeats 3 --workload open --rate 7`. Full table: [`experiments/results/open_loop/results.md`](experiments/results/open_loop/results.md).

![Server requests per second over time for each retry strategy under open-loop arrivals](experiments/results/open_loop/chart.png)

Mean of 3 repeats; about 1,795 calls arrived during the outage in every config.

| | naive | backoff, no jitter | backoff, full jitter | resilient | + breaker | + budget | + breaker + budget |
|---|---|---|---|---|---|---|---|
| server requests during the 5 s outage | 4,374 | 4,449 | 4,234 | 3,829 | **447** | 2,627 | **446** |
| calls shed by the in-flight cap | 892 | 683 | 618 | 50 | 0 | 0 | 0 |
| outage-time calls that failed | 751 | 838 | 794 | 1,250 | 1,796 | 1,792 | 1,795 |
| p95 latency, calls started during outage | 5,720 ms | 5,364 ms | 4,952 ms | 2,009 ms | **74 ms** | 620 ms | 66 ms |
| recovery to 90% of baseline success rate | 250 ms | 250 ms | 250 ms | 0 ms | 917 ms | 0 ms | 917 ms |

What changes when arrivals don't wait:

- **The retry budget now helps.** It cut outage load by 31% against plain resilient (2,627 vs 3,829 requests) and p95 for outage-time calls from 2,009 ms to 620 ms. That confirms the closed-loop explanation above: the budget limits retries, and only an open loop stops a fast failure from turning into an earlier next call. The cost is that almost every outage-time call fails (1,792 of ~1,795, against 1,250).
- **The breaker matters most: 88% less outage load** (447 vs 3,829) and a 74 ms p95, again paid for with ~0.9 s slower recovery. Adding the budget on top changed nothing measurable (446 vs 447): once the breaker is open, there are no retries left for the budget to refuse.
- **Without a deadline, an outage becomes a backlog.** Calls keep arriving while earlier ones are still retrying, so the three no-deadline configs hit the 20-in-flight cap and shed 600-900 calls. Their load stays high for about 2 s after the outage ends while the backlog drains (visible in the chart). Their p95 for outage-time calls is 5-6 s.
- **Jitter made little difference to load here** (4,234 vs 4,449 requests). The closed loop's synchronized waves don't form, because new arrivals keep desynchronizing the clients. The in-flight cap also limits naive, so its amplification here (1.71) understates what an uncapped client would send.
- **This run found a bug in `TokenBucket`.** The first open-loop run showed resilient calls lasting up to 3.2 s against a 2 s deadline. `acquire(max_wait=...)` checked the deadline only after taking the bucket's lock. A call queued behind the client's other in-flight calls could spend its whole budget in the queue and then sleep for tokens on top. Time in the queue now counts against `max_wait`, with regression tests. After the fix, the slowest outage-time call took 2,086 ms. The numbers above are from the re-run.

### Slow-failure outage

In the runs above the server answers 503 at once. A struggling service often fails slowly instead, so this run holds each request for 1 s during the outage before answering 503 (closed loop, otherwise the same as the first table). Command: `python -m experiments.outage --repeats 3 --outage-mode slow --slow-delay 1.0`. Full table: [`experiments/results/slow_outage/results.md`](experiments/results/slow_outage/results.md).

![Server requests per second over time for each retry strategy when the outage holds each request for 1 s](experiments/results/slow_outage/chart.png)

Mean of 3 repeats.

| | naive | backoff, no jitter | backoff, full jitter | resilient | + breaker | + budget | + breaker + budget | + breaker, 0.25 s attempt timeout |
|---|---|---|---|---|---|---|---|---|
| server requests during the 5 s outage | 252 | 201 | 239 | 251 | 251 | 251 | 252 | **353** |
| calls started during outage / failed | 50 / 0 | 50 / 0 | 50 / 0 | 150 / 100 | 150 / 150 | 150 / 100 | 150 / 150 | 1,308 / 1,307 |
| p95 latency, calls started during outage | 5,073 ms | 5,527 ms | **7,270 ms** | 2,002 ms | 2,002 ms | 2,002 ms | 2,002 ms | **254 ms** |
| failed calls, whole run | 0 | 0 | 0 | 100 | **622** | 100 | **622** | 1,566 |
| recovery to 90% of baseline success rate | 250 ms | 583 ms | **2,250 ms** | 333 ms | **1,417 ms** | 417 ms | 1,250 ms | 750 ms |

The last config is the breaker config with a 0.25 s per-attempt timeout instead of 2 s.

What changes when failures are slow:

- **The slowness itself caps the load, so retry strategy barely matters for load.** Each closed-loop client has one request in flight, and every request now takes 1 s, so 50 clients cannot send more than ~250 requests in 5 s. Every config with a 2 s attempt timeout landed at 201-252, against 7,572 for naive retries in the fast outage. Here a thread or connection pool fills up instead, and the cost moves to latency.
- **Without a deadline, calls wait out the whole outage.** Naive calls started during the outage took 5.1 s (p95) and all eventually succeeded. Full-jitter backoff was the *slowest* (7.3 s p95, 2.3 s recovery): slow attempts plus random backoff push some calls well past the outage end. The 2 s deadline caps waiting at 2.0 s and fails two thirds of those calls instead.
- **The circuit breaker tripped too late and hurt.** It opens after 5 consecutive failures, and each failure now takes ~1 s, so it opened about 5 s in, just as the outage ended. It then refused healthy calls for its 1 s cool-off: 622 failed calls against 100 for plain resilient, recovery 1,417 ms against 333 ms, and no load reduction during the outage. A count-based threshold is really a time threshold: `failure_threshold × time per failure`.
- **A short attempt timeout makes the breaker work against slow failures, at a price.** Cutting each attempt at 0.25 s turns a 1 s slow failure into a 0.25 s one, so the breaker opens part-way into the outage, and the chart shows load tapering to probes only by about 7.5 s. Outage-time calls failed in 254 ms (p95) instead of waiting 2 s, and recovery took 750 ms instead of 1,417 ms. But total outage load went *up* 41% (353 vs 251), because until the breaker opened, each client was sending attempts up to four times as often. Those abandoned requests also still occupied the server for their full second. A slow-call rule would not have helped here: the breaker only learns an attempt was slow when it ends, which is the same 1 s. The attempt timeout is the lever, and it has to sit above normal latency (p95 here is ~5 ms) with room to spare.
- **The budget did nothing here**, because calls rarely got to retry within the 2 s deadline.
- **This run found a measurement bug.** The mock server stamped each request when it *finished*, so every held request landed 1 s late. The first slow-outage run showed every config at ~200 outage requests and a flat 200 req/s peak. Requests are now bucketed by arrival time, with a regression test, and the numbers above are from the re-run. Fast-outage requests finish within milliseconds, so the shift there is at most a few requests near a bucket edge; those runs were not repeated.

### Intermittent outage

Here the outage fails 60% of requests at random and serves the rest, so a retried call usually succeeds within a few attempts. This run adds `resilient+rate-breaker`: the breaker also opens when half of the last 2 s of calls failed (at least 10 calls). Command: `python -m experiments.outage --repeats 3 --outage-failure-rate 0.6`. Full table: [`experiments/results/intermittent_outage/results.md`](experiments/results/intermittent_outage/results.md).

![Server requests per second over time for each retry strategy when 60% of requests fail during the outage](experiments/results/intermittent_outage/chart.png)

Mean of 3 repeats; selected configs.

| | naive | resilient | + breaker | + budget | + rate breaker |
|---|---|---|---|---|---|
| server requests during the 5 s outage | **4,924** | 1,992 | 1,610 | 2,259 | **1,287** |
| calls started during outage / failed | 1,975 / **0** | 859 / **33** | 1,474 / 805 | 1,376 / 486 | 1,780 / **1,240** |
| p95 latency, calls started during outage | 84 ms | 1,066 ms | 480 ms | 440 ms | 239 ms |
| recovery to 90% of baseline success rate | 0 ms | 500 ms | 750 ms | 0 ms | 750 ms |

What a partial failure shows:

- **Retries are what make a partial outage survivable.** With 60% of requests failing, plain resilient lost only 33 of 859 outage-time calls (4%), at 1.15x amplification for the whole run. Naive lost none, but sent 2.5x the load (4,924 requests).
- **The rate breaker cut load the most among the configs with a deadline (1,287 requests, -35% against resilient), and that is the problem.** Once it opens, it refuses calls that a retry would have rescued: 1,240 of 1,780 outage-time calls failed. A breaker sheds load on the assumption that the dependency is down. Here the dependency was 40% up, and the caller lost most of what it could have had.
- **The consecutive-count breaker did trip on random failures.** Five failures in a row at a 60% failure rate is a 7.8% chance per run of five attempts, which comes up often over thousands of attempts. It failed 805 calls. The unit test where it never trips uses a strictly alternating pattern, and real random failures are not like that.
- Which breaker to use depends on what the dependency can take. If 60% failures mean it is overloaded and needs relief, the rate breaker's shedding is the point. If it is a flaky but healthy dependency, retries alone serve users better.

Caveats: client and server run on one machine over localhost, so there is no network latency or variance and they compete for CPU. The server answers outage 503s from middleware almost for free, whereas a real failing service is usually slower and more expensive per request. The closed-loop workload favors strategies that fail slowly; the open-loop run does not, but its per-client in-flight cap limits how much a misbehaving client can send. These numbers show relative behavior, not production capacity.

## Testing approach

- **`FakeClock`** advances instantly and records every sleep, so a test asserts the *exact* jittered delays for a seeded RNG, and that a `Retry-After` beyond the deadline produces *no* sleep at all.
- **`httpx.MockTransport`** scripts responses and exceptions per attempt (`tests/conftest.py`), and covers 503→503→200, 4xx, POST with and without a key, timeouts, `ValueError` from an event hook, and so on.
- **Property-style deadline test**: 200 seeds of a slow, flaky simulated server confirm that total fake time never exceeds the deadline.
- **Token bucket** tests check burst, exact refill waits, refill capped at capacity, and that concurrent acquirers never get more than `capacity + rate·t` tokens by time `t`.
- **Integration**: the real FastAPI app runs in-process through `httpx.ASGITransport`, with client and server sharing one `FakeClock`, so server rate limiting and outages also run on fake time.
- One unit test uses real time (~50 ms) to prove the deadline cuts a hung attempt.

Current suite: **502 tests, all passing in about 2 s** (`pytest -q`, Python 3.12.3; CI also runs 3.11). `pytest --cov` reports 99% line+branch coverage of `resilab` and `mock_server` combined, measured on 2026-12-08. No coverage threshold is enforced.

## Limitations

- Single process: the `TokenBucket` is in-memory and per event loop, not a distributed limiter.
- The circuit breaker and retry budget are per client instance and in memory. A fleet of instances does not share them.
- Retries rebuild the request from its arguments. Streaming (generator) request bodies cannot be replayed.
- The experiment runs client and server on one machine over localhost, so there is no network variance and the two share CPU (see caveats above).
- The deadline is enforced by the event loop, so a busy loop can overshoot it by a few ms (up to 86 ms observed in the experiments).
- `AttemptEvent.url`, DEBUG logs and exception messages drop the query string by default (`log_query=True` keeps it). Headers and bodies are never logged, but the path is, so do not put secrets in URL paths.
- The mock server is a local test tool: its `/admin/*` endpoints are unauthenticated. The request timeline is capped (`max_timeline`, default 1,000,000 entries, with drops counted), but orders and idempotency keys stay in memory until `/admin/reset`. Bind it to localhost only.
- `Retry-After` HTTP-dates are compared with the local wall clock, so clock skew between client and server shifts the wait.

## Future work

- A slow-call rule for services that degrade without failing (slow successes). The slow outage above did not need one: a short attempt timeout was enough.
- Distributed rate limiting (e.g. a Redis token bucket), which trades accuracy for coordination cost.
- Experiment across two machines with injected network latency.

## License

MIT. See [LICENSE](LICENSE).
