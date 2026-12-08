"""resilab: resilient async HTTP client primitives built on httpx."""

from resilab.breaker import CircuitBreaker, HostCircuitBreakers
from resilab.budget import RetryBudget
from resilab.client import ResilientClient, attempt_history
from resilab.clock import Clock, FakeClock, RealClock
from resilab.errors import CircuitOpen, DeadlineExceeded, ResilabError, RetriesExhausted
from resilab.events import AttemptEvent
from resilab.policy import RetryPolicy
from resilab.ratelimit import TokenBucket
from resilab.retry_after import parse_retry_after

__version__ = "0.1.0"

__all__ = [
    "AttemptEvent",
    "CircuitBreaker",
    "CircuitOpen",
    "Clock",
    "DeadlineExceeded",
    "FakeClock",
    "HostCircuitBreakers",
    "RealClock",
    "ResilabError",
    "ResilientClient",
    "RetriesExhausted",
    "RetryBudget",
    "RetryPolicy",
    "TokenBucket",
    "__version__",
    "attempt_history",
    "parse_retry_after",
]
