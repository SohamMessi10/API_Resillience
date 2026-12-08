"""Retry policy: how long to wait between attempts and what may be retried."""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field
from typing import Literal

import httpx

Jitter = Literal["full", "equal", "none"]

DEFAULT_RETRY_STATUSES: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

# Transport failures where retrying is reasonable. Connection-level errors
# (refused, reset, server hung up) and every httpx timeout. Protocol errors on
# *our* side (LocalProtocolError), decoding errors and anything not raised by
# the transport are deliberately absent: a retry would fail the same way.
DEFAULT_RETRY_EXCEPTIONS: tuple[type[BaseException], ...] = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.WriteError,
    httpx.RemoteProtocolError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
)

DEFAULT_IDEMPOTENT_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})

IDEMPOTENCY_HEADER = "Idempotency-Key"


@dataclass(frozen=True)
class RetryPolicy:
    """Immutable retry configuration.

    ``max_attempts`` counts the first try, so ``max_attempts=4`` means up to
    three retries.

    Backoff for the retry after failed attempt ``n`` (1-based) is built from
    ``cap = min(max_delay, base_delay * multiplier ** (n - 1))``:

    * ``"full"``  -> ``uniform(0, cap)`` (AWS "full jitter"; the default)
    * ``"equal"`` -> ``cap / 2 + uniform(0, cap / 2)``
    * ``"none"``  -> ``cap`` (deterministic; every client retries in lockstep)
    """

    max_attempts: int = 4
    base_delay: float = 0.1
    max_delay: float = 5.0
    multiplier: float = 2.0
    jitter: Jitter = "full"
    # Any set or iterable is accepted; __post_init__ stores frozensets / a tuple.
    retry_statuses: Set[int] = DEFAULT_RETRY_STATUSES
    retry_exceptions: Iterable[type[BaseException]] = DEFAULT_RETRY_EXCEPTIONS
    idempotent_methods: Set[str] = DEFAULT_IDEMPOTENT_METHODS
    respect_retry_after: bool = True
    max_retry_after: float = 30.0
    rng: random.Random = field(default_factory=random.Random, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("delays must be >= 0")
        if self.multiplier < 1:
            raise ValueError("multiplier must be >= 1")
        if self.jitter not in ("full", "equal", "none"):
            raise ValueError(f"unknown jitter mode: {self.jitter!r}")
        if self.max_retry_after < 0:
            raise ValueError("max_retry_after must be >= 0")
        # Normalise so callers may pass plain sets / lowercase method names.
        object.__setattr__(self, "retry_statuses", frozenset(self.retry_statuses))
        object.__setattr__(self, "retry_exceptions", tuple(self.retry_exceptions))
        object.__setattr__(
            self, "idempotent_methods", frozenset(m.upper() for m in self.idempotent_methods)
        )

    def backoff_cap(self, attempt: int) -> float:
        """Upper bound of the delay after failed attempt ``attempt`` (1-based)."""
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        try:
            raw = self.base_delay * self.multiplier ** (attempt - 1)
        except OverflowError:
            raw = float("inf")
        return min(self.max_delay, raw)

    def backoff(self, attempt: int) -> float:
        """Delay before the next attempt, after failed attempt ``attempt``."""
        cap = self.backoff_cap(attempt)
        if self.jitter == "none":
            return cap
        if self.jitter == "equal":
            return cap / 2 + self.rng.uniform(0, cap / 2)
        return self.rng.uniform(0, cap)

    def is_retryable_status(self, status_code: int) -> bool:
        return status_code in self.retry_statuses

    def is_retryable_exception(self, exc: BaseException) -> bool:
        return isinstance(exc, tuple(self.retry_exceptions))

    def is_method_retryable(self, method: str, headers: Mapping[str, str] | httpx.Headers) -> bool:
        """Whether a request may safely be sent more than once.

        Idempotent methods always may. Anything else (POST, PATCH) only when
        the caller attached an ``Idempotency-Key`` so the server can
        de-duplicate; without one, a retry after a lost response could create
        a second order or a second charge.
        """
        if method.upper() in self.idempotent_methods:
            return True
        key = httpx.Headers(headers).get(IDEMPOTENCY_HEADER)
        return bool(key and key.strip())
