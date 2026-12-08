"""Parsing for the ``Retry-After`` response header (RFC 9110 section 10.2.3).

The header comes in two forms:

* delay-seconds: ``Retry-After: 120``
* HTTP-date:     ``Retry-After: Wed, 21 Oct 2015 07:28:00 GMT``

:func:`parse_retry_after` turns either form into a number of seconds to wait,
or ``None`` when the value is missing or unparseable (callers ignore it then).
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime


def parse_retry_after(
    value: str | None,
    wall_time: Callable[[], float] = time.time,
) -> float | None:
    """Return the delay in seconds that ``value`` asks for, or ``None`` if invalid.

    * Decimal seconds are accepted (``"1.5"``) even though the RFC only allows
      integers: real servers send them, and rejecting them would only make the
      client retry sooner than the server asked.
    * Negative seconds and dates in the past mean "retry now" and return ``0.0``.
    * ``wall_time`` returns the current Unix time; it is injectable so that
      HTTP-date handling is testable without depending on the real date.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None

    seconds = _parse_seconds(text)
    if seconds is not None:
        return max(0.0, seconds)

    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None or when.tzinfo is None:
        # RFC 9110 dates are always GMT; a naive datetime means the input was
        # not a valid HTTP-date (e.g. "-0000" style local time).
        return None
    return max(0.0, when.timestamp() - wall_time())


def _parse_seconds(text: str) -> float | None:
    # Only plain decimal numbers count; float() would also accept "inf", "nan",
    # "1e3" and "_" separators, none of which a server legitimately sends.
    body = text[1:] if text[0] in "+-" else text
    if not body or not all(ch.isdigit() or ch == "." for ch in body) or body.count(".") > 1:
        return None
    if body == ".":
        return None
    number = float(text)
    return number if math.isfinite(number) else None
