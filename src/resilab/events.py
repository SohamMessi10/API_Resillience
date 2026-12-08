"""Structured per-attempt events for observability."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

Decision = Literal["success", "retry", "give_up"]


@dataclass(frozen=True)
class AttemptEvent:
    """What happened on one attempt and what the client decided next.

    * ``status`` is set when a response arrived; ``exception_type`` when the
      attempt raised instead.
    * ``elapsed`` is the time the attempt itself took, in clock seconds.
    * ``delay`` is the sleep chosen before the next attempt (0 unless
      ``decision == "retry"``).
    * ``reason`` is a short human-readable explanation of the decision.
    """

    attempt: int
    method: str
    url: str
    status: int | None
    exception_type: str | None
    elapsed: float
    decision: Decision
    delay: float
    reason: str


EventCallback = Callable[[AttemptEvent], None]
