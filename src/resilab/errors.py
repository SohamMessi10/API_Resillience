"""Exceptions raised by :class:`resilab.ResilientClient`."""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from resilab.events import AttemptEvent


class ResilabError(Exception):
    """Base class. ``history`` holds one :class:`AttemptEvent` per attempt made."""

    def __init__(
        self,
        message: str,
        history: Sequence[AttemptEvent] = (),
        last_response: httpx.Response | None = None,
        last_exception: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.history: tuple[AttemptEvent, ...] = tuple(history)
        self.last_response = last_response
        self.last_exception = last_exception

    @property
    def attempts(self) -> int:
        return len(self.history)


class DeadlineExceeded(ResilabError, TimeoutError):
    """The request's overall deadline ran out, or would run out before the next attempt.

    Raised *before* sleeping when the chosen delay (backoff or ``Retry-After``)
    cannot fit in the remaining budget: the client never sleeps only to fail.
    ``last_response`` is set when the last attempt produced a response.
    """


class RetriesExhausted(ResilabError):
    """Every allowed attempt failed with a retryable transport error.

    ``last_exception`` is also chained as ``__cause__``. Exhaustion on a
    retryable *status* does not raise: the last response is returned instead.
    """


class CircuitOpen(ResilabError):
    """The client's circuit breaker is open, so no request was sent.

    ``retry_in`` is the number of seconds until the breaker will let a probe through.
    ``history`` holds the attempts made in this call before the circuit opened, if any.
    """

    def __init__(
        self,
        message: str,
        history: Sequence[AttemptEvent] = (),
        last_response: httpx.Response | None = None,
        last_exception: BaseException | None = None,
        retry_in: float = 0.0,
    ) -> None:
        super().__init__(message, history, last_response, last_exception)
        self.retry_in = retry_in
