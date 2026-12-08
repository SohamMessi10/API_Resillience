# PROGRESS

PROJECT: API Resilience Lab
CURRENT VERSION: 0.1.0
CURRENT PHASE / STATUS: Tiers 1-4 VERIFIED, plus hardening and an open-loop experiment. Pushed to GitHub as stacked PRs #1-#10 for Soham to review. CI green on #1-#9 (Python 3.11 + 3.12).

ARCHITECTURE:
1. `resilab.ResilientClient` wraps `httpx.AsyncClient` and runs the retry loop.
2. `RetryPolicy` (frozen dataclass) decides what is retryable and how long to back off.
3. `TokenBucket` limits attempts per second on the client; every attempt, retries included, takes a token.
4. `Clock` (real or fake) is the only source of time, so tests never sleep.
5. Each attempt emits an `AttemptEvent` to an optional callback and to the `resilab` logger.

TECH STACK (pinned in pyproject.toml, versions checked on PyPI 2026-12-08):
- Python 3.12.3 locally (requires-python >= 3.11)
- httpx 0.29.0 (runtime dependency)
- fastapi 0.165.2 (starlette 1.10.0, pydantic 2.14.4), uvicorn 0.56.0 (mock server)
- pytest 9.2.0, pytest-asyncio 1.5.0 (asyncio_mode=auto), pytest-cov 7.1.0, ruff 0.17.6
- setuptools 84.2.1 (build backend)

COMPLETED:
- Scaffold: pyproject, src layout, ruff + pytest config, MIT license. VERIFIED
- Clock protocol, RealClock, FakeClock (records sleeps, timeout() guard). VERIFIED
- Retry-After parser (delay-seconds, decimal seconds, HTTP-date, garbage -> None). VERIFIED
- RetryPolicy: exponential backoff, full / equal / no jitter, status + exception + method classification. VERIFIED
- TokenBucket: continuous refill, FIFO lock, max_wait, try_acquire. VERIFIED
- ResilientClient: retry loop, idempotency gating, overall deadline, Retry-After, rate-limiter hookup, events, logging. VERIFIED
- Mock server (`mock_server.create_app`): /ok, /status/{code}, /slow, /flaky, /fail-then-ok, /limited, POST /orders (+ lose_first_n), /orders/count, /admin/outage, /admin/stats, /admin/timeline, /admin/reset. VERIFIED (in-process tests + manual uvicorn run)
- Integration tests: client + server in-process with one shared FakeClock (spec items 15-18). VERIFIED
- CI workflow (.github/workflows/ci.yml, Python 3.11 + 3.12). IMPLEMENTED (not yet run on GitHub; both versions pass locally)
- examples/quickstart.py. VERIFIED (run against uvicorn on localhost)
- Outage experiment (`python -m experiments.outage`): uvicorn subprocess, 50 clients, 4 configs, 3 repeats. VERIFIED (ran 2026-12-08; results committed in experiments/results/)
- README with design decisions and measured results; usage snippet run against the mock server. VERIFIED
- Tier 4: CircuitBreaker (closed/open/half-open, injectable clock) + client integration raising CircuitOpen. VERIFIED
- Tier 4: RetryBudget (sliding window, ratio + min_retries) + client integration. VERIFIED
- Experiment re-run with 6 configs (adds resilient+breaker, resilient+budget), 3 repeats. VERIFIED (2026-12-08 05:01 UTC)
- Self-audit: documented URL/query-string logging and unauthenticated in-memory mock-server admin endpoints as limitations. VERIFIED (docs)
- docs/portfolio.md: resume bullets, LinkedIn text, interview points, demo script; numbers only from the committed experiment run. VERIFIED against results.md
- Experiment: open-loop Poisson workload (`--workload open --rate --max-in-flight`, shed calls recorded), `--outage-mode fast|slow`, resilient+breaker+budget config. Open loop and closed loop both re-run with 3 repeats after the TokenBucket fix. VERIFIED (2026-12-08 05:25-05:50 UTC)
- TokenBucket.acquire: max_wait now bounds the time queued for the lock as well as the refill sleep (bug found by the open-loop run). VERIFIED (regression tests fail before the fix, pass after)
- Slow-failure outage run (`--outage-mode slow --slow-delay 1.0`, closed loop, 3 repeats, 8 configs incl. a 0.25 s attempt-timeout breaker), published in experiments/results/slow_outage/. VERIFIED (2026-12-08 06:25 UTC)
- CircuitBreaker failure-rate rule (`failure_rate_threshold`, `minimum_calls`, `window`), also on HostCircuitBreakers. VERIFIED (unit tests, a reference-model property test checked by mutation, and a client-level test against an intermittently failing server)
- Intermittent outages (`failure_rate` on /admin/outage, `--outage-failure-rate`) and a resilient+rate-breaker config; 60% run published in experiments/results/intermittent_outage/. VERIFIED (2026-12-08 06:41 UTC)
- Mock server buckets requests by arrival time, not completion (bug found by the first slow-outage run). VERIFIED (regression test fails before the fix, pass after)

NEXT:
- Soham: review and merge PRs #1 -> #10 in order (stacked), with merge commits.
- Soham: review and merge the stacked PRs in order.

KNOWN BUGS:
- Fast-outage results (closed and open loop) were produced before the arrival-time fix. Requests there finish within ms, so at most a few requests near a 250 ms bucket edge could move; not re-run.
- Deadline overshoot under event-loop load: in the experiment, the slowest call under a 2.000 s deadline took up to 2.046 s in the closed loop and 2.086 s in the open loop (50 clients + server on 4 CPUs). Inherent to cooperative scheduling; documented, not fixed.

TECHNICAL DEBT:
- Mock server keeps orders and idempotency keys in memory until /admin/reset (the timeline is capped).
- Coverage gaps: two defensive branches in client.py that a single fake clock cannot reach, plus the unreachable loop-exit assertion.
- Retried requests are rebuilt from the original kwargs each attempt; streaming (generator) bodies cannot be replayed and are not supported for retries.

DECISIONS + WHY:
- Exhaustion on a retryable status returns the last response, with history in `response.extensions["resilab.attempts"]` (read via `resilab.attempt_history`). Keeps the return type a plain `httpx.Response`, so callers' code does not change.
- Exhaustion on a retryable exception raises `RetriesExhausted` chained to the last error. A non-retryable exception propagates unchanged.
- A retryable failure on POST/PATCH without `Idempotency-Key` also raises `RetriesExhausted` (attempts=1) with reason text, so all "transport failed and we stopped" outcomes look the same.
- `DeadlineExceeded` subclasses `TimeoutError` so generic timeout handling still catches it.
- Retry-After: delay = max(backoff, min(retry_after, max_retry_after)). The clamp only limits the server's request; it never shortens our own backoff.
- If the next delay is >= the remaining deadline, raise immediately instead of sleeping to fail.
- Decimal Retry-After values ("1.5") are accepted although RFC 9110 only allows integers; rejecting them would make the client retry *sooner* than asked.
- Retryable exceptions: ConnectError, ReadError, WriteError, RemoteProtocolError and all four httpx timeouts. Verified class names against httpx 0.29.0.
- Per-attempt timeout is `min(attempt_timeout, remaining)`; because httpx applies it per phase, the client also wraps each attempt in `clock.timeout(remaining)` (asyncio.timeout for RealClock, no-op for FakeClock).
- A failing `on_event` callback is logged and ignored, so metrics problems cannot fail requests.
- Integration tests use httpx.ASGITransport (verified to work with AsyncClient in httpx 0.29.0). Client and server share one FakeClock, so a client Retry-After sleep moves server time and refills the server's bucket deterministically.
- Mock server reuses resilab.TokenBucket (try_acquire) for /limited.
- Outage requests may set `start_in_s` so the experiment schedules the outage on the server's clock rather than racing an admin call.
- POST /orders?lose_first_n=N commits the order, then replaces the response with 503: the exact case where retrying without a key duplicates work.
- Actions pinned to actions/checkout@v7 and actions/setup-python@v7 (latest major tags per git ls-remote, 2026-12-08).
- Experiment: clients are built before t0 behind an asyncio.Barrier; httpx.AsyncClient construction (SSL context) otherwise showed up as ~0.5 s of missing load at the start of each run (seen in a smoke run, fixed before the measured runs).
- Experiment adds a 4th config (full jitter without deadline or bucket) to separate the effect of jitter from the deadline and bucket.
- Experiment chart: small multiples (one panel per config, shared axes) instead of 4 overlapping lines; colors from the dataviz skill's reference palette.
- Breaker health rules: retryable 5xx, transport errors and mid-attempt deadline = failure; 429, non-retryable 5xx and non-retryable exceptions = neutral (frees the half-open probe); everything else, 4xx included = success.
- When an attempt trips the breaker, the client gives up immediately rather than sleeping the backoff first. If that attempt was also the last one allowed, RetriesExhausted wins.
- Retry budget is checked last before a retry, so a retry refused by the deadline or breaker never spends budget.
- Hardening pass (PRs #6-#8): strict mypy in CI; py.typed shipped; Hypothesis property tests; ASCII-only Retry-After digits (crash found by Hypothesis); rate-limit waits that would use the whole deadline are refused before sleeping; responses inside DeadlineExceeded/CircuitOpen carry history; query strings dropped from events/logs by default (log_query=True opts in); mock-server timeline capped.
- Finding: under 60% random failures the rate breaker cut outage load most but failed 1,240 of 1,780 outage-time calls, while plain retries lost 33 of 859. The consecutive-count breaker also tripped (random failures do line up). Reported as is.
- Decision: experiment chart panels share one colour; every panel is titled, so per-panel colours encoded nothing and capped the chart at 8 configs.
- Decision: no slow-call breaker rule for now. A breaker learns an attempt was slow only when it ends, so it would trip no sooner than the failure count did; a short per-attempt timeout does (measured).
- Finding: the retry budget raised outage load in the closed loop (1,691 vs 1,136 requests) and lowered it in the open loop (2,627 vs 3,829). Both reported as measured.
- Shed open-loop calls count as failed logical calls but are left out of the retry-amplification denominator, because they never reached the server.
- Commit authorship: commits on the PR branches were re-authored from the environment's default identity to Soham's GitHub noreply address (trees, messages, dates and Co-Authored-By lines unchanged), at Soham's request.
- httpx is pinned exactly (==0.29.0) as the handoff asked; a published library would normally use a compatible range.

ENVIRONMENT VARIABLES: none

COMMANDS VERIFIED:
- `python3.12 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"`
- `ruff check .` and `ruff format --check .`: clean
- `pytest -q`: 357 passed (Tier 1, 2026-12-08)
- `pytest -q`: 394 passed on Python 3.12.3 and on Python 3.11.18 (Tier 2, 2026-12-08)
- `uvicorn mock_server.app:app --port 8000` + `python examples/quickstart.py`: ran, outputs 200 after 3 attempts and 1 order
- `python -m experiments.outage --repeats 3`: completed in about 5 min (2026-12-08 04:43 UTC)
- `pytest -q`: 399 passed; `pytest --cov`: 97% line+branch over resilab + mock_server (Tier 3)
- `pytest -q`: 434 passed; `pytest --cov`: 97% (Tier 4)
- `pytest -q`: 484 passed; `pytest --cov`: 99% line+branch over resilab + mock_server (after hardening and the TokenBucket fix)
- `pytest -q`: 502 passed; `pytest --cov`: 99% (after the failure-rate breaker)
- `python -m experiments.outage --repeats 3 --workload open --rate 7 --out experiments/results/open_loop` and `python -m experiments.outage --repeats 3`, 7 configs each: completed (2026-12-08 05:25 and 05:50 UTC)
- `python -m experiments.outage --repeats 3` with 6 configs: completed in about 7 min (2026-12-08 05:01 UTC)
- GitHub Actions CI: green on PRs #1-#9 (3.11 and 3.12), re-checked after the authorship rewrite
- Fresh-clone check (git clone of the local repo into a temp dir, new Python 3.12 venv, `pip install -e ".[dev]"`, `ruff check .`, `ruff format --check .`, `pytest -q`): VERIFIED, 399 passed (2026-12-08). Not yet verified from a GitHub clone: nothing has been pushed.
- `pytest --cov`: 97% line+branch coverage of src/resilab (Tier 1)

LAST VERIFIED WORKING STATE: head of claude/experiment-open-loop (2026-12-08)

CONCEPTS TO REVIEW:
- Full jitter vs equal jitter vs no jitter; why synchronized retries cause load spikes.
- Idempotency keys and at-least-once delivery.
- Deadlines vs attempt counts; deadline propagation.
- Token bucket refill math; asyncio.Lock fairness (FIFO).
- Retry-After semantics (RFC 9110 section 10.2.3).
- Circuit breaker states; consecutive-failure vs failure-rate triggers.
- Retry budgets; open-loop vs closed-loop load and why it changed the budget result.
