# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). Nothing has been released yet; the
version in `pyproject.toml` (0.1.0) is the one the first release will carry.

## [Unreleased]

### Added

- `ResilientClient`: async httpx wrapper with an overall deadline, per-attempt
  timeouts, exponential backoff with full, equal or no jitter, `Retry-After`
  (seconds and HTTP-date, clamped), and retries of POST/PATCH only when the
  request carries an `Idempotency-Key`.
- `TokenBucket` client-side rate limiter; every attempt, retries included,
  spends a token.
- `CircuitBreaker` (closed / open / half-open) and `HostCircuitBreakers` (one
  breaker per host, LRU-bounded); calls fail fast with `CircuitOpen`.
- Optional failure-rate rule for `CircuitBreaker` and `HostCircuitBreakers`
  (`failure_rate_threshold`, `minimum_calls`, `window`): opens on the share of
  failures in a sliding window, not just on consecutive failures.
- `RetryBudget`: caps retries at a fraction of recent calls over a sliding
  window.
- Attempt history on every response (`attempt_history()`), including
  responses carried by `DeadlineExceeded` and `CircuitOpen`.
- `on_event` callback and DEBUG logging per attempt; query strings are dropped
  unless `log_query=True`.
- Injectable `Clock` (`RealClock`, `FakeClock`) so tests never sleep.
- `py.typed`; the package type-checks under strict mypy.
- FastAPI mock server (`mock_server`) with outage injection (fast or slow
  failures), rate limiting, lost responses and idempotent order creation.
- Outage experiment (`python -m experiments.outage`) with closed- and
  open-loop workloads, 7 client configs and committed results.
- Mock-server outages can fail only a share of requests (`failure_rate`);
  the experiment exposes it as `--outage-failure-rate`.
- CI: ruff, mypy and pytest on Python 3.11 and 3.12, plus a job that builds
  the package, runs `twine check` and imports the installed wheel.
- Dependabot for pip and GitHub Actions; pre-commit config.

### Fixed

- `parse_retry_after` crashed on non-ASCII digits such as "¹" (found by a
  Hypothesis property test).
- A rate-limit wait equal to the remaining deadline slept and then failed; it
  is now refused up front.
- The mock server stamped each request when it finished rather than when it
  arrived, so requests held by a slow outage were counted one delay late.
- `TokenBucket.acquire(max_wait=...)` did not count time spent queued for its
  lock, so a call could overrun its deadline by more than a second under
  concurrency (found by the open-loop experiment).
