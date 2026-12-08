import random
from typing import Any

import httpx
import pytest

from resilab.policy import RetryPolicy


def test_defaults_match_spec() -> None:
    p = RetryPolicy()
    assert (p.max_attempts, p.base_delay, p.max_delay, p.multiplier, p.jitter) == (
        4,
        0.1,
        5.0,
        2.0,
        "full",
    )


def test_policy_is_frozen() -> None:
    p = RetryPolicy()
    with pytest.raises(AttributeError):
        p.max_attempts = 10  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"base_delay": -1},
        {"max_delay": -1},
        {"multiplier": 0.5},
        {"jitter": "decorrelated"},
    ],
)
def test_invalid_config_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


def test_no_jitter_is_exact_geometric_sequence_capped() -> None:
    p = RetryPolicy(base_delay=0.1, multiplier=2.0, max_delay=1.0, jitter="none")
    got = [p.backoff(n) for n in range(1, 8)]
    assert got == pytest.approx([0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 1.0])


def test_huge_attempt_number_does_not_overflow() -> None:
    p = RetryPolicy(jitter="none", max_delay=5.0)
    assert p.backoff(5000) == 5.0


def test_attempt_is_one_based() -> None:
    with pytest.raises(ValueError):
        RetryPolicy().backoff(0)


def test_full_jitter_is_seeded_and_within_cap() -> None:
    a = RetryPolicy(rng=random.Random(42))
    b = RetryPolicy(rng=random.Random(42))
    seq_a = [a.backoff(n) for n in range(1, 10)]
    seq_b = [b.backoff(n) for n in range(1, 10)]
    assert seq_a == seq_b
    for n, delay in enumerate(seq_a, start=1):
        assert 0.0 <= delay <= a.backoff_cap(n)


def test_full_jitter_matches_uniform_draws() -> None:
    p = RetryPolicy(rng=random.Random(7))
    ref = random.Random(7)
    expected = [ref.uniform(0, min(5.0, 0.1 * 2 ** (n - 1))) for n in range(1, 6)]
    assert [p.backoff(n) for n in range(1, 6)] == pytest.approx(expected)


def test_full_jitter_spreads_delays() -> None:
    p = RetryPolicy(rng=random.Random(1), base_delay=1.0, max_delay=1.0)
    delays = [p.backoff(1) for _ in range(1000)]
    assert min(delays) < 0.05
    assert max(delays) > 0.95
    assert 0.4 < sum(delays) / len(delays) < 0.6


def test_equal_jitter_keeps_at_least_half_the_cap() -> None:
    p = RetryPolicy(rng=random.Random(3), jitter="equal", base_delay=1.0, max_delay=1.0)
    delays = [p.backoff(1) for _ in range(500)]
    assert all(0.5 <= d <= 1.0 for d in delays)


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
def test_transient_statuses_retryable(status: int) -> None:
    assert RetryPolicy().is_retryable_status(status)


@pytest.mark.parametrize("status", [200, 201, 301, 400, 401, 403, 404, 409, 422, 501, 505])
def test_other_statuses_not_retryable(status: int) -> None:
    assert not RetryPolicy().is_retryable_status(status)


def test_custom_statuses_accept_plain_set() -> None:
    p = RetryPolicy(retry_statuses={418})
    assert isinstance(p.retry_statuses, frozenset)
    assert p.is_retryable_status(418)
    assert not p.is_retryable_status(503)


_REQ = httpx.Request("GET", "http://x")


@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectError("refused", request=_REQ),
        httpx.ConnectTimeout("t", request=_REQ),
        httpx.ReadTimeout("t", request=_REQ),
        httpx.WriteTimeout("t", request=_REQ),
        httpx.PoolTimeout("t", request=_REQ),
        httpx.ReadError("reset", request=_REQ),
        httpx.RemoteProtocolError("server disconnected", request=_REQ),
    ],
)
def test_transport_errors_retryable(exc: BaseException) -> None:
    assert RetryPolicy().is_retryable_exception(exc)


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bug"),
        httpx.LocalProtocolError("bad header"),
        httpx.DecodingError("gzip", request=_REQ),
        httpx.UnsupportedProtocol("ftp", request=_REQ),
    ],
)
def test_other_exceptions_not_retryable(exc: BaseException) -> None:
    assert not RetryPolicy().is_retryable_exception(exc)


@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "PUT", "DELETE", "get"])
def test_idempotent_methods_retryable_without_key(method: str) -> None:
    assert RetryPolicy().is_method_retryable(method, {})


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_unsafe_methods_need_idempotency_key(method: str) -> None:
    p = RetryPolicy()
    assert not p.is_method_retryable(method, {})
    assert not p.is_method_retryable(method, {"Idempotency-Key": "   "})
    assert p.is_method_retryable(method, {"Idempotency-Key": "abc"})
    assert p.is_method_retryable(method, httpx.Headers({"idempotency-key": "abc"}))


def test_negative_max_retry_after_rejected() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_retry_after=-1)
