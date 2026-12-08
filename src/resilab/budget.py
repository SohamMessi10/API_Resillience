"""Retry budget: cap retries as a fraction of recent traffic.

Backoff limits how fast one call retries. A budget limits how much retrying
the client does in total: over the last ``window`` seconds, retries may be at
most ``min_retries + ratio * calls`` (calls = first attempts). With
``ratio=0.2`` the client can add at most ~20% load on top of its normal
traffic, however bad things get, instead of multiplying it by
``max_attempts``. ``min_retries`` lets a low-traffic client still retry.
(Finagle and gRPC use the same idea.)
"""

from __future__ import annotations

from collections import deque

from resilab.clock import Clock, RealClock


class RetryBudget:
    def __init__(
        self,
        ratio: float = 0.2,
        min_retries: int = 10,
        window: float = 10.0,
        clock: Clock | None = None,
    ) -> None:
        if ratio < 0:
            raise ValueError("ratio must be >= 0")
        if min_retries < 0:
            raise ValueError("min_retries must be >= 0")
        if window <= 0:
            raise ValueError("window must be > 0")
        self.ratio = ratio
        self.min_retries = min_retries
        self.window = window
        self._clock: Clock = clock or RealClock()
        self._calls: deque[float] = deque()
        self._retries: deque[float] = deque()

    def _prune(self) -> None:
        cutoff = self._clock.now() - self.window
        for q in (self._calls, self._retries):
            while q and q[0] <= cutoff:
                q.popleft()

    def record_call(self) -> None:
        """Count a call's first attempt."""
        self._prune()
        self._calls.append(self._clock.now())

    def allowed(self) -> float:
        """Retries allowed in the current window."""
        self._prune()
        return self.min_retries + self.ratio * len(self._calls)

    def try_spend(self) -> bool:
        """Take one retry from the budget if there is room; never waits."""
        if len(self._retries) + 1 > self.allowed():
            return False
        self._retries.append(self._clock.now())
        return True

    @property
    def retries_in_window(self) -> int:
        self._prune()
        return len(self._retries)
