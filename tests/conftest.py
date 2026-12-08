from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterable

import httpx

from resilab import ResilientClient, RetryPolicy
from resilab.clock import FakeClock
from resilab.events import AttemptEvent

Step = int | BaseException | httpx.Response | Callable[[httpx.Request], httpx.Response]


class Script:
    """A MockTransport handler that plays back a fixed sequence of outcomes.

    Each step is a status code, a ready-made response, an exception to raise,
    or a callable. The last step repeats once the script runs out.
    """

    def __init__(self, steps: Iterable[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps[min(len(self.requests), len(self.steps)) - 1]
        if isinstance(step, BaseException):
            if isinstance(step, httpx.RequestError):
                step._request = request  # httpx exceptions carry their request
            raise step
        if isinstance(step, int):
            return httpx.Response(step, request=request)
        if isinstance(step, httpx.Response):
            return step
        return step(request)

    @property
    def calls(self) -> int:
        return len(self.requests)


def make_client(
    steps: Iterable[Step],
    *,
    seed: int = 0,
    clock: FakeClock | None = None,
    events: list[AttemptEvent] | None = None,
    wall_time: Callable[[], float] = time.time,
    **policy_kwargs: object,
) -> tuple[ResilientClient, Script, FakeClock]:
    clock = clock or FakeClock()
    script = Script(steps)
    policy = RetryPolicy(rng=random.Random(seed), **policy_kwargs)  # type: ignore[arg-type]
    client = ResilientClient(
        policy=policy,
        clock=clock,
        on_event=events.append if events is not None else None,
        wall_time=wall_time,
        transport=httpx.MockTransport(script),
        base_url="http://test",
    )
    return client, script, clock
