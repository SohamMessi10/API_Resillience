"""The self-contained examples run on FakeClock and tell the story their docstrings claim."""

from examples import circuit_breaker
from resilab.clock import FakeClock


async def test_circuit_breaker_example_fails_fast_then_recovers() -> None:
    clock = FakeClock()
    outcomes = await circuit_breaker.main(clock=clock, verbose=False)
    # One call exhausts its 2 attempts, the breaker opens, and the remaining
    # outage-time calls are refused locally or end on a failed probe.
    assert outcomes["503"] == 1
    assert outcomes["CircuitOpen"] == 9
    assert outcomes["200"] == 5
    # 2 (first call) + 1 (the attempt that trips it) + 2 failed probes + 5 successes,
    # against up to 30 for the same calls without a breaker.
    assert outcomes["server_requests"] == 10
