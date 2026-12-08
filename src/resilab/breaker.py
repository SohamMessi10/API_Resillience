"""Circuit breaker: stop calling a dependency that keeps failing.

States:

* ``closed``: calls flow. Consecutive failures are counted; reaching
  ``failure_threshold`` opens the circuit. Optionally, the circuit also
  opens when the share of failed calls over the last ``window`` seconds
  reaches ``failure_rate_threshold`` (once at least ``minimum_calls``
  outcomes are in the window), which catches intermittent failures that
  never line up consecutively.
* ``open``: calls are refused immediately, without touching the network,
  until ``recovery_timeout`` has passed.
* ``half_open``: one probe call at a time is let through. Success closes the
  circuit; failure opens it again and restarts the timer.

Retries with backoff limit how *fast* a client hammers a failing server; a
breaker limits *whether* it does at all. During a long outage, a closed-loop
client still sends ``max_attempts`` requests per call; an open breaker sends
none until the next probe.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from typing import Literal

from resilab.clock import Clock, RealClock

State = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    """Circuit breaker on an injectable clock: consecutive failures, plus an
    optional failure-rate rule.

    Not tied to HTTP: callers ask :meth:`allow` before a call and report the
    outcome with :meth:`record_success`, :meth:`record_failure`, or
    :meth:`record_neutral` (for outcomes that say nothing about the
    dependency's health, so a half-open probe slot is released).
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 5.0,
        clock: Clock | None = None,
        *,
        failure_rate_threshold: float | None = None,
        minimum_calls: int = 10,
        window: float = 10.0,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout <= 0:
            raise ValueError("recovery_timeout must be > 0")
        if failure_rate_threshold is not None and not 0 < failure_rate_threshold <= 1:
            raise ValueError("failure_rate_threshold must be in (0, 1]")
        if minimum_calls < 1:
            raise ValueError("minimum_calls must be >= 1")
        if window <= 0:
            raise ValueError("window must be > 0")
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_rate_threshold = failure_rate_threshold
        self.minimum_calls = minimum_calls
        self.window = window
        self._clock: Clock = clock or RealClock()
        self._state: State = "closed"
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False
        # (time, failed) for health-bearing outcomes while closed; only kept
        # when the failure-rate rule is on.
        self._outcomes: deque[tuple[float, bool]] = deque()

    @property
    def state(self) -> State:
        """Current state; an expired ``open`` reads as ``half_open``."""
        if self._state == "open" and self._clock.now() - self._opened_at >= self.recovery_timeout:
            self._state = "half_open"
            self._probe_in_flight = False
        return self._state

    @property
    def consecutive_failures(self) -> int:
        return self._failures

    def retry_in(self) -> float:
        """Seconds until an open circuit lets a probe through (0 if not open)."""
        if self.state != "open":
            return 0.0
        return max(0.0, self._opened_at + self.recovery_timeout - self._clock.now())

    def allow(self) -> bool:
        """Whether a call may proceed now. In ``half_open`` this claims the probe slot."""
        state = self.state
        if state == "closed":
            return True
        if state == "open":
            return False
        if self._probe_in_flight:
            return False
        self._probe_in_flight = True
        return True

    @property
    def failure_rate(self) -> float | None:
        """Share of failed calls in the current window, or None if the rule is
        off or fewer than ``minimum_calls`` outcomes are in the window."""
        if self.failure_rate_threshold is None:
            return None
        self._prune()
        if len(self._outcomes) < self.minimum_calls:
            return None
        return sum(failed for _, failed in self._outcomes) / len(self._outcomes)

    def record_success(self) -> None:
        if self.state == "half_open":
            self._outcomes.clear()  # the probe proved recovery: start a fresh window
        else:
            self._observe(failed=False)
        self._failures = 0
        self._probe_in_flight = False
        self._state = "closed"

    def record_failure(self) -> None:
        state = self.state
        self._probe_in_flight = False
        if state == "half_open":
            self._open()
            return
        self._failures += 1
        self._observe(failed=True)
        rate = self.failure_rate
        if self._failures >= self.failure_threshold or (
            rate is not None
            and self.failure_rate_threshold is not None
            and rate >= self.failure_rate_threshold
        ):
            self._open()

    def record_neutral(self) -> None:
        """The call ended without telling us anything about health; free the probe slot."""
        self._probe_in_flight = False

    def _observe(self, failed: bool) -> None:
        if self.failure_rate_threshold is not None:
            self._outcomes.append((self._clock.now(), failed))

    def _prune(self) -> None:
        cutoff = self._clock.now() - self.window
        while self._outcomes and self._outcomes[0][0] <= cutoff:
            self._outcomes.popleft()

    def _open(self) -> None:
        # Outcomes stay as they are: nothing is recorded while open or
        # half-open, and the probe that closes the circuit starts a fresh window.
        self._state = "open"
        self._opened_at = self._clock.now()


class HostCircuitBreakers:
    """One :class:`CircuitBreaker` per host, created on first use.

    A client that talks to several hosts should not stop calling all of them
    because one is down. Breakers share the same settings and clock. At most
    ``max_hosts`` are kept; beyond that the least recently used is forgotten
    (it starts closed again if that host comes back), so a client that hits
    many distinct hosts cannot grow this without bound.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 5.0,
        clock: Clock | None = None,
        max_hosts: int = 1024,
        *,
        failure_rate_threshold: float | None = None,
        minimum_calls: int = 10,
        window: float = 10.0,
    ) -> None:
        if max_hosts < 1:
            raise ValueError("max_hosts must be >= 1")
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_rate_threshold = failure_rate_threshold
        self.minimum_calls = minimum_calls
        self.window = window
        self.max_hosts = max_hosts
        self._clock = clock
        self._new_breaker()  # validate the shared settings now, not on the first request
        self._breakers: OrderedDict[str, CircuitBreaker] = OrderedDict()

    def for_host(self, host: str) -> CircuitBreaker:
        key = host.lower()
        breaker = self._breakers.get(key)
        if breaker is None:
            breaker = self._new_breaker()
            self._breakers[key] = breaker
            if len(self._breakers) > self.max_hosts:
                self._breakers.popitem(last=False)
        else:
            self._breakers.move_to_end(key)
        return breaker

    def _new_breaker(self) -> CircuitBreaker:
        return CircuitBreaker(
            self.failure_threshold,
            self.recovery_timeout,
            self._clock,
            failure_rate_threshold=self.failure_rate_threshold,
            minimum_calls=self.minimum_calls,
            window=self.window,
        )

    def hosts(self) -> list[str]:
        return list(self._breakers)

    def __len__(self) -> int:
        return len(self._breakers)
