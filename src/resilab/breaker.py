"""Circuit breaker: stop calling a dependency that keeps failing.

States:

* ``closed``: calls flow. Consecutive failures are counted; reaching
  ``failure_threshold`` opens the circuit.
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

from collections import OrderedDict
from typing import Literal

from resilab.clock import Clock, RealClock

State = Literal["closed", "open", "half_open"]


class CircuitBreaker:
    """Consecutive-failure circuit breaker on an injectable clock.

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
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout <= 0:
            raise ValueError("recovery_timeout must be > 0")
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._clock: Clock = clock or RealClock()
        self._state: State = "closed"
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False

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

    def record_success(self) -> None:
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
        if self._failures >= self.failure_threshold:
            self._open()

    def record_neutral(self) -> None:
        """The call ended without telling us anything about health; free the probe slot."""
        self._probe_in_flight = False

    def _open(self) -> None:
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
    ) -> None:
        if max_hosts < 1:
            raise ValueError("max_hosts must be >= 1")
        # Validate the shared settings now rather than on the first request.
        CircuitBreaker(failure_threshold, recovery_timeout, clock)
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.max_hosts = max_hosts
        self._clock = clock
        self._breakers: OrderedDict[str, CircuitBreaker] = OrderedDict()

    def for_host(self, host: str) -> CircuitBreaker:
        key = host.lower()
        breaker = self._breakers.get(key)
        if breaker is None:
            breaker = CircuitBreaker(self.failure_threshold, self.recovery_timeout, self._clock)
            self._breakers[key] = breaker
            if len(self._breakers) > self.max_hosts:
                self._breakers.popitem(last=False)
        else:
            self._breakers.move_to_end(key)
        return breaker

    def hosts(self) -> list[str]:
        return list(self._breakers)

    def __len__(self) -> int:
        return len(self._breakers)
