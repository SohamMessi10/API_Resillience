"""Time sources.

Everything in resilab that waits or measures time goes through a ``Clock``.
Production code uses :class:`RealClock`; tests use :class:`FakeClock`, which
advances instantly and records every sleep so backoff sequences can be
asserted exactly without the test suite ever sleeping for real.
"""

from __future__ import annotations

import asyncio
import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float:
        """Monotonic time in seconds."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait for ``seconds`` (non-positive values return immediately)."""
        ...


class RealClock:
    """Wall-clock implementation backed by ``time.monotonic`` and ``asyncio.sleep``."""

    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))


class FakeClock:
    """Deterministic clock for tests.

    ``sleep`` advances ``now()`` by the requested amount, records the duration
    in :attr:`sleeps`, and yields control to the event loop once so concurrent
    tasks interleave the same way they would with a real clock.
    """

    def __init__(self, start: float = 0.0) -> None:
        self._now = float(start)
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("cannot move a clock backwards")
        self._now += seconds

    async def sleep(self, seconds: float) -> None:
        seconds = max(0.0, float(seconds))
        self.sleeps.append(seconds)
        self._now += seconds
        await asyncio.sleep(0)
