"""Property-based tests for Retry-After parsing."""

from email.utils import formatdate

from hypothesis import given
from hypothesis import strategies as st

from resilab.retry_after import parse_retry_after

NOW = 1_700_000_000.0


@given(st.text())
def test_never_raises_and_never_negative(value: str) -> None:
    result = parse_retry_after(value, wall_time=lambda: NOW)
    assert result is None or result >= 0.0


@given(st.integers(min_value=0, max_value=10**9))
def test_integer_seconds_round_trip(n: int) -> None:
    assert parse_retry_after(str(n), wall_time=lambda: NOW) == float(n)


@given(st.integers(min_value=1, max_value=10**6))
def test_negative_seconds_mean_now(n: int) -> None:
    assert parse_retry_after(f"-{n}", wall_time=lambda: NOW) == 0.0


@given(st.integers(min_value=-(10**8), max_value=10**8))
def test_http_date_matches_offset(offset: int) -> None:
    header = formatdate(NOW + offset, usegmt=True)
    result = parse_retry_after(header, wall_time=lambda: NOW)
    assert result == max(0.0, float(offset))
