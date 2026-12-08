"""Client-side token-bucket rate limiter."""

from __future__ import annotations

import asyncio

from resilab.clock import Clock, RealClock


class TokenBucket:
    """Continuous-refill token bucket.

    The bucket holds at most ``capacity`` tokens and refills at ``rate`` tokens
    per second, computed lazily from the clock (no background task):
    ``tokens = min(capacity, tokens + elapsed * rate)``.

    :meth:`acquire` waits exactly as long as the refill needs, using a single
    ``clock.sleep`` rather than polling. An ``asyncio.Lock`` serialises
    acquirers, so concurrent callers are served in FIFO order and can never
    jointly take more than ``capacity + rate * elapsed`` tokens.

    The bucket is per-process and per-event-loop. It is not a distributed rate
    limiter.
    """

    def __init__(self, rate: float, capacity: float, clock: Clock | None = None) -> None:
        if rate <= 0:
            raise ValueError("rate must be > 0")
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self.rate = float(rate)
        self.capacity = float(capacity)
        self._clock: Clock = clock or RealClock()
        self._tokens = self.capacity
        self._last = self._clock.now()
        self._lock = asyncio.Lock()

    @property
    def tokens(self) -> float:
        """Tokens available right now (refills as a side effect)."""
        self._refill()
        return self._tokens

    def _refill(self) -> None:
        now = self._clock.now()
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
        self._last = now

    def _check(self, n: float) -> None:
        if n <= 0:
            raise ValueError("n must be > 0")
        if n > self.capacity:
            raise ValueError(f"cannot acquire {n} tokens from a bucket of capacity {self.capacity}")

    def try_acquire(self, n: float = 1) -> bool:
        """Take ``n`` tokens if they are available now; never waits."""
        self._check(n)
        self._refill()
        if self._tokens >= n:
            self._tokens -= n
            return True
        return False

    def wait_time(self, n: float = 1) -> float:
        """Seconds until ``n`` tokens would be available (0 if they are now)."""
        self._check(n)
        self._refill()
        return max(0.0, (n - self._tokens) / self.rate)

    async def acquire(self, n: float = 1, max_wait: float | None = None) -> float:
        """Wait for and take ``n`` tokens. Returns the seconds spent waiting.

        If ``max_wait`` is given and the required wait would use all of it
        (``wait >= max_wait``, unless no wait is needed), nothing is taken,
        nothing is slept, and :class:`TimeoutError` is raised. The client
        passes its remaining deadline here: a wait that consumes the whole
        budget would only leave it to fail with no time to send the request.
        """
        self._check(n)
        async with self._lock:
            wait = self.wait_time(n)
            if max_wait is not None and wait > 0 and wait >= max_wait:
                raise TimeoutError(f"token wait {wait:.3f}s exceeds max_wait {max_wait:.3f}s")
            if wait > 0:
                await self._clock.sleep(wait)
                self._refill()
            # Float rounding can leave the balance a hair below n after the
            # exact-length sleep; never let it go negative.
            self._tokens = max(0.0, self._tokens - n)
            return wait
