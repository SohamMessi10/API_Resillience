"""ResilientClient: an ``httpx.AsyncClient`` wrapper that retries safely."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from resilab.clock import Clock, RealClock
from resilab.errors import RetriesExhausted
from resilab.events import AttemptEvent, Decision, EventCallback
from resilab.policy import RetryPolicy

logger = logging.getLogger("resilab")

HISTORY_EXTENSION = "resilab.attempts"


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

    Every returned response carries its attempt history; read it with
    :func:`attempt_history`.
    """

    def __init__(
        self,
        *,
        policy: RetryPolicy | None = None,
        attempt_timeout: float = 10.0,
        clock: Clock | None = None,
        on_event: EventCallback | None = None,
        client: httpx.AsyncClient | None = None,
        **client_kwargs: Any,
    ) -> None:
        if attempt_timeout <= 0:
            raise ValueError("attempt_timeout must be > 0")
        if client is not None and client_kwargs:
            raise TypeError("pass either client= or httpx.AsyncClient kwargs, not both")
        self.policy = policy or RetryPolicy()
        self.attempt_timeout = attempt_timeout
        self._clock: Clock = clock or RealClock()
        self._on_event = on_event
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(**client_kwargs)

    async def __aenter__(self) -> ResilientClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def request(self, method: str, url: httpx.URL | str, **kwargs: Any) -> httpx.Response:
        if "timeout" in kwargs:
            raise TypeError("use attempt_timeout on the client instead of timeout=")
        method = method.upper()
        policy = self.policy
        history: list[AttemptEvent] = []
        url_text = str(self._client.base_url.join(url)) if self._client.base_url else str(url)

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
            if self._on_event is not None:
                self._on_event(event)

        for attempt in range(1, policy.max_attempts + 1):
            started = self._clock.now()
            try:
                response = await self._client.request(
                    method, url, timeout=self.attempt_timeout, **kwargs
                )
            except Exception as exc:
                elapsed = self._clock.now() - started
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
                record(attempt, elapsed, "retry", type(exc).__name__, exc=exc, delay=delay)
                await self._clock.sleep(delay)
                continue

            elapsed = self._clock.now() - started
            status = response.status_code
            if not policy.is_retryable_status(status):
                decision: Decision = "success" if status < 400 else "give_up"
                reason = "ok" if status < 400 else "non-retryable status"
                record(attempt, elapsed, decision, reason, status=status)
                return self._finish(response, history)
            stop = self._stop_reason(attempt, method, kwargs)
            if stop:
                record(attempt, elapsed, "give_up", stop, status=status)
                return self._finish(response, history)
            delay = policy.backoff(attempt)
            record(attempt, elapsed, "retry", f"status {status}", status=status, delay=delay)
            await self._clock.sleep(delay)

        raise AssertionError("unreachable: the last attempt always returns or raises")

    def _stop_reason(self, attempt: int, method: str, kwargs: dict[str, Any]) -> str | None:
        """Why a retryable failure must not be retried, or None to retry."""
        headers = httpx.Headers(self._client.headers)
        headers.update(httpx.Headers(kwargs.get("headers")))
        if not self.policy.is_method_retryable(method, headers):
            return f"{method} is not idempotent and has no Idempotency-Key"
        if attempt >= self.policy.max_attempts:
            return "max_attempts reached"
        return None

    @staticmethod
    def _finish(response: httpx.Response, history: list[AttemptEvent]) -> httpx.Response:
        response.extensions[HISTORY_EXTENSION] = tuple(history)
        return response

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
