import random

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
def test_invalid_config_rejected(kwargs: dict) -> None:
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
