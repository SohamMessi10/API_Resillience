"""ResilientClient: an ``httpx.AsyncClient`` wrapper that retries safely."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from resilab.breaker import CircuitBreaker, HostCircuitBreakers
from resilab.budget import RetryBudget
from resilab.clock import Clock, RealClock
from resilab.errors import CircuitOpen, DeadlineExceeded, RetriesExhausted
from resilab.events import AttemptEvent, Decision, EventCallback
from resilab.policy import RetryPolicy
from resilab.ratelimit import TokenBucket
from resilab.retry_after import parse_retry_after

logger = logging.getLogger("resilab")

HISTORY_EXTENSION = "resilab.attempts"


def _expired(guard: object, left: float | None) -> bool:
    """Whether a TimeoutError came from the deadline guard rather than the request.

    asyncio.Timeout knows; its timer may fire a hair before the clock reaches
    the deadline, so comparing clock readings alone is not reliable. Other
    clocks fall back to checking the remaining time.
    """
    expired = getattr(guard, "expired", None)
    if callable(expired):
        return bool(expired())
    return left is not None and left <= 0


def attempt_history(response: httpx.Response) -> tuple[AttemptEvent, ...]:
    """The attempts that led to ``response`` (empty if it did not come from resilab)."""
    return tuple(response.extensions.get(HISTORY_EXTENSION, ()))


class ResilientClient:
    """Retrying async HTTP client.

    Wraps an ``httpx.AsyncClient``; pass one in via ``client=`` (you keep
    ownership and must close it) or let resilab create one from
    ``**client_kwargs`` (closed by :meth:`aclose` / ``async with``).

    Outcomes of :meth:`request`:

    * success or non-retryable status: the response, unchanged. resilab never
      calls ``raise_for_status``.
    * retryable status with no attempts left: the last response.
    * retryable transport error with no attempts left: :class:`RetriesExhausted`
      (``__cause__`` is the last error).
    * non-retryable exception: re-raised unchanged after one attempt.
    * overall deadline spent, or the next delay would not fit in it:
      :class:`DeadlineExceeded`, raised before sleeping.

    With a ``circuit_breaker``, an open circuit raises :class:`CircuitOpen`
    before any request is sent, including between retries of one call. Pass a
    :class:`HostCircuitBreakers` to keep a separate breaker per host.

    With a ``retry_budget``, a retry that would exceed the budget is not made:
    the call ends as if it had run out of attempts.

    With a ``rate_limiter``, a token is taken before every attempt, retries
    included. The wait counts against the deadline.

    ``AttemptEvent.url``, DEBUG logs and exception messages omit the query
    string unless ``log_query=True``.

    Every returned response carries its attempt history; read it with
    :func:`attempt_history`.
    """

    def __init__(
        self,
        *,
        policy: RetryPolicy | None = None,
        attempt_timeout: float = 10.0,
        deadline: float | None = None,
        rate_limiter: TokenBucket | None = None,
        circuit_breaker: CircuitBreaker | HostCircuitBreakers | None = None,
        retry_budget: RetryBudget | None = None,
        clock: Clock | None = None,
        on_event: EventCallback | None = None,
        wall_time: Callable[[], float] = time.time,
        log_query: bool = False,
        client: httpx.AsyncClient | None = None,
        **client_kwargs: Any,
    ) -> None:
        if attempt_timeout <= 0:
            raise ValueError("attempt_timeout must be > 0")
        if client is not None and client_kwargs:
            raise TypeError("pass either client= or httpx.AsyncClient kwargs, not both")
        self.policy = policy or RetryPolicy()
        if deadline is not None and deadline <= 0:
            raise ValueError("deadline must be > 0")
        self.attempt_timeout = attempt_timeout
        self.deadline = deadline
        self.rate_limiter = rate_limiter
        self.circuit_breaker = circuit_breaker
        self.retry_budget = retry_budget
        self._clock: Clock = clock or RealClock()
        self._on_event = on_event
        self._wall_time = wall_time
        self.log_query = log_query
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(**client_kwargs)

    async def __aenter__(self) -> ResilientClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def request(
        self,
        method: str,
        url: httpx.URL | str,
        *,
        deadline: float | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send a request with retries.

        ``deadline`` is the total budget in seconds for every attempt and every
        sleep together (defaults to the client's ``deadline``; ``None`` means
        no overall limit). Each attempt's timeout is
        ``min(attempt_timeout, remaining)``.
        """
        if "timeout" in kwargs:
            raise TypeError("use attempt_timeout / deadline instead of timeout=")
        method = method.upper()
        policy = self.policy
        clock = self._clock
        history: list[AttemptEvent] = []
        full_url = self._client.base_url.join(url) if self._client.base_url else httpx.URL(url)
        # Query strings often carry tokens or personal data; keep them out of
        # events, logs and exception messages unless asked.
        url_text = str(full_url if self.log_query else full_url.copy_with(query=None))
        budget = self.deadline if deadline is None else deadline
        if budget is not None and budget <= 0:
            raise ValueError("deadline must be > 0")
        deadline_at = None if budget is None else clock.now() + budget
        last_response: httpx.Response | None = None
        last_exc: BaseException | None = None

        def remaining() -> float | None:
            return None if deadline_at is None else deadline_at - clock.now()

        def record(
            attempt: int,
            elapsed: float,
            decision: Decision,
            reason: str,
            *,
            status: int | None = None,
            exc: BaseException | None = None,
            delay: float = 0.0,
        ) -> None:
            event = AttemptEvent(
                attempt=attempt,
                method=method,
                url=url_text,
                status=status,
                exception_type=type(exc).__name__ if exc is not None else None,
                elapsed=elapsed,
                decision=decision,
                delay=delay,
                reason=reason,
            )
            history.append(event)
            self._emit(event)

        def deadline_exceeded(message: str) -> DeadlineExceeded:
            return DeadlineExceeded(
                f"{method} {url_text}: {message} (deadline {budget}s, {len(history)} attempt(s))",
                history,
                last_response=self._attach(last_response, history),
                last_exception=last_exc,
            )

        breaker = self._breaker_for(full_url)
        if self.retry_budget is not None:
            self.retry_budget.record_call()

        for attempt in range(1, policy.max_attempts + 1):
            left = remaining()
            if left is not None and left <= 0:
                raise deadline_exceeded("no time left before attempt")
            if breaker is not None and not breaker.allow():
                wait = breaker.retry_in()
                raise CircuitOpen(
                    f"{method} {url_text}: circuit open, next probe in {wait:.3f}s "
                    f"({len(history)} attempt(s) made)",
                    history,
                    last_response=self._attach(last_response, history),
                    last_exception=last_exc,
                    retry_in=wait,
                )
            if self.rate_limiter is not None:
                # Every attempt spends a token, retries included: a retry is
                # real load on the server, so it must count against the budget.
                try:
                    await self.rate_limiter.acquire(max_wait=left)
                except TimeoutError:
                    if breaker is not None:
                        breaker.record_neutral()
                    raise deadline_exceeded("rate-limit wait exceeds remaining deadline") from None
                left = remaining()
                if left is not None and left <= 0:
                    if breaker is not None:
                        breaker.record_neutral()
                    raise deadline_exceeded("no time left after rate-limit wait")
            timeout = self.attempt_timeout if left is None else min(self.attempt_timeout, left)

            started = clock.now()
            # httpx applies the timeout per phase (connect, write, read), so one
            # attempt could exceed it; the clock's timeout bounds the whole attempt.
            guard = clock.timeout(left) if left is not None else contextlib.nullcontext()
            try:
                async with guard:
                    response = await self._client.request(method, url, timeout=timeout, **kwargs)
            except Exception as exc:
                elapsed = clock.now() - started
                last_exc, last_response = exc, None
                deadline_hit = isinstance(exc, TimeoutError) and _expired(guard, remaining())
                self._report_exception(breaker, exc, deadline_hit)
                if deadline_hit:
                    record(attempt, elapsed, "give_up", "deadline reached mid-attempt", exc=exc)
                    raise deadline_exceeded("deadline reached during attempt") from exc
                if not policy.is_retryable_exception(exc):
                    record(attempt, elapsed, "give_up", "non-retryable exception", exc=exc)
                    raise
                stop = self._stop_reason(attempt, method, kwargs)
                if stop:
                    record(attempt, elapsed, "give_up", stop, exc=exc)
                    raise RetriesExhausted(
                        f"{method} {url_text} failed after {attempt} attempt(s): {stop}",
                        history,
                        last_exception=exc,
                    ) from exc
                delay = policy.backoff(attempt)
                reason = type(exc).__name__
                status = None
            else:
                elapsed = clock.now() - started
                last_exc, last_response = None, response
                status = response.status_code
                self._report_status(breaker, status)
                if not policy.is_retryable_status(status):
                    decision: Decision = "success" if status < 400 else "give_up"
                    reason = "ok" if status < 400 else "non-retryable status"
                    record(attempt, elapsed, decision, reason, status=status)
                    return self._finish(response, history)
                stop = self._stop_reason(attempt, method, kwargs)
                if stop:
                    record(attempt, elapsed, "give_up", stop, status=status)
                    return self._finish(response, history)
                delay, reason = self._delay_for_response(attempt, response)

            if breaker is not None and breaker.state == "open":
                # This attempt's failure tripped the breaker: retrying is
                # pointless, and sleeping first would only delay the bad news.
                why = f"{reason}; circuit opened"
                record(attempt, elapsed, "give_up", why, status=status, exc=last_exc)
                wait = breaker.retry_in()
                raise CircuitOpen(
                    f"{method} {url_text}: {why}, next probe in {wait:.3f}s",
                    history,
                    last_response=self._attach(last_response, history),
                    last_exception=last_exc,
                    retry_in=wait,
                ) from last_exc
            left = remaining()
            if left is not None and delay >= left:
                why = f"{reason}; delay {delay:.3f}s does not fit in remaining {max(left, 0):.3f}s"
                record(attempt, elapsed, "give_up", why, status=status, exc=last_exc)
                raise deadline_exceeded(why) from last_exc
            if self.retry_budget is not None and not self.retry_budget.try_spend():
                # Checked last, so a retry refused for another reason (deadline,
                # breaker) never spends budget.
                why = f"{reason}; retry budget exhausted"
                record(attempt, elapsed, "give_up", why, status=status, exc=last_exc)
                if last_response is not None:
                    return self._finish(last_response, history)
                raise RetriesExhausted(
                    f"{method} {url_text} failed after {attempt} attempt(s): "
                    "retry budget exhausted",
                    history,
                    last_exception=last_exc,
                ) from last_exc
            record(attempt, elapsed, "retry", reason, status=status, exc=last_exc, delay=delay)
            await clock.sleep(delay)

        raise AssertionError("unreachable: the last attempt always returns or raises")

    def _breaker_for(self, url: httpx.URL) -> CircuitBreaker | None:
        configured = self.circuit_breaker
        if isinstance(configured, HostCircuitBreakers):
            return configured.for_host(url.host)
        return configured

    def _report_status(self, breaker: CircuitBreaker | None, status: int) -> None:
        """Tell the breaker what a response says about the server's health.

        Retryable 5xx = failure. 429 = neutral: the server is alive and has
        asked us to slow down, which Retry-After already handles. Anything
        else, 4xx included, means the server is up and answering.
        """
        if breaker is None:
            return
        if status >= 500 and self.policy.is_retryable_status(status):
            breaker.record_failure()
        elif status == 429 or status >= 500:
            breaker.record_neutral()
        else:
            breaker.record_success()

    def _report_exception(
        self, breaker: CircuitBreaker | None, exc: BaseException, deadline_hit: bool
    ) -> None:
        if breaker is None:
            return
        if deadline_hit or self.policy.is_retryable_exception(exc):
            breaker.record_failure()
        else:
            breaker.record_neutral()  # our bug, not the server's

    def _emit(self, event: AttemptEvent) -> None:
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "attempt=%d %s %s status=%s exception=%s elapsed=%.3fs decision=%s "
                "delay=%.3fs reason=%s",
                event.attempt,
                event.method,
                event.url,
                event.status,
                event.exception_type,
                event.elapsed,
                event.decision,
                event.delay,
                event.reason,
            )
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                # A broken metrics hook must not turn into a failed request.
                logger.exception("resilab on_event callback raised; ignoring")

    def _stop_reason(self, attempt: int, method: str, kwargs: dict[str, Any]) -> str | None:
        """Why a retryable failure must not be retried, or None to retry."""
        headers = httpx.Headers(self._client.headers)
        headers.update(httpx.Headers(kwargs.get("headers")))
        if not self.policy.is_method_retryable(method, headers):
            return f"{method} is not idempotent and has no Idempotency-Key"
        if attempt >= self.policy.max_attempts:
            return "max_attempts reached"
        return None

    def _delay_for_response(self, attempt: int, response: httpx.Response) -> tuple[float, str]:
        """Backoff for a retryable response, raised to honor ``Retry-After``.

        delay = max(backoff, min(retry_after, max_retry_after)). An invalid
        header is ignored and noted in the reason.
        """
        policy = self.policy
        delay = policy.backoff(attempt)
        reason = f"status {response.status_code}"
        raw = response.headers.get("Retry-After")
        if raw is None or not policy.respect_retry_after:
            return delay, reason
        retry_after = parse_retry_after(raw, self._wall_time)
        if retry_after is None:
            return delay, f"{reason}; ignored invalid Retry-After {raw!r}"
        clamped = min(retry_after, policy.max_retry_after)
        note = f"Retry-After {retry_after:g}s"
        if clamped < retry_after:
            note += f" clamped to {clamped:g}s"
        if clamped > delay:
            return clamped, f"{reason}; {note}"
        return delay, f"{reason}; {note} below backoff"

    @staticmethod
    def _finish(response: httpx.Response, history: list[AttemptEvent]) -> httpx.Response:
        response.extensions[HISTORY_EXTENSION] = tuple(history)
        return response

    @classmethod
    def _attach(
        cls, response: httpx.Response | None, history: list[AttemptEvent]
    ) -> httpx.Response | None:
        """Give a response carried by an exception the same history as a returned one."""
        return None if response is None else cls._finish(response, history)

    async def get(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def head(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("HEAD", url, **kwargs)

    async def options(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("OPTIONS", url, **kwargs)

    async def post(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)
