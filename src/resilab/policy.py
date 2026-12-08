"""Retry policy: how long to wait between attempts and what may be retried."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Literal

Jitter = Literal["full", "equal", "none"]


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
