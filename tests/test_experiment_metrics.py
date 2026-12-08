"""Pure metric helpers of the outage experiment (no server, no network)."""

from typing import Any

import pytest

from experiments.outage import (
    METRIC_ROWS,
    CallRecord,
    aggregate,
    fmt,
    outage_line,
    percentile,
    recovery_time,
)


def test_percentile_interpolates() -> None:
    assert percentile([], 0.5) is None
    assert percentile([3.0], 0.95) == 3.0
    assert percentile([1, 2, 3, 4], 0.5) == pytest.approx(2.5)
    assert percentile(list(range(101)), 0.95) == pytest.approx(95)


def _steady(start: float, end: float, per_bucket: int, ok: bool = True) -> list[CallRecord]:
    out = []
    t = start
    while t < end:
        out += [CallRecord(t, t + 0.01, ok, 1, "200" if ok else "503")] * per_bucket
        t += 0.25
    return out


def test_recovery_time_finds_first_bucket_back_at_baseline() -> None:
    records = (
        _steady(1.0, 5.0, 10)
        + _steady(5.0, 10.0, 10, ok=False)
        + _steady(10.0, 10.5, 2)  # trickle right after the outage
        + _steady(10.5, 12.0, 10)
    )
    assert recovery_time(records, (5.0, 10.0)) == pytest.approx(0.5)


def test_recovery_time_none_without_baseline_or_recovery() -> None:
    assert recovery_time([], (5.0, 10.0)) is None
    assert recovery_time(_steady(1.0, 5.0, 10), (5.0, 10.0)) is None


def test_aggregate_reports_mean_and_range() -> None:
    keys = [key for key, _ in METRIC_ROWS]
    runs: list[dict[str, Any]] = [dict.fromkeys(keys, 1.0), dict.fromkeys(keys, 3.0)]
    runs[1]["recovery_time_s"] = None
    agg = aggregate(runs)
    assert agg["server_requests"] == {"mean": 2.0, "min": 1.0, "max": 3.0, "n": 2}
    assert agg["recovery_time_s"] == {"mean": 1.0, "min": 1.0, "max": 1.0, "n": 1}


def test_fmt_units() -> None:
    cell = {"mean": 0.0123, "min": 0.01, "max": 0.015, "n": 3}
    assert fmt("latency_p95_s", cell) == "12 (10-15)"
    assert fmt("retry_amplification", {"mean": 1.851, "min": 1.79, "max": 1.93, "n": 3}) == (
        "1.85 (1.79-1.93)"
    )
    assert fmt("failed_calls", {"mean": 50.0, "min": 50, "max": 50, "n": 3}) == "50"
    assert fmt("recovery_time_s", {"mean": None, "min": None, "max": None, "n": 0}) == "n/a"


def test_outage_line_names_the_mode() -> None:
    assert outage_line({}) == "- Outage mode: fast (503 at once)"
    assert outage_line({"outage_mode": "slow", "slow_delay_s": 1.5}) == (
        "- Outage mode: slow (each request held 1.5 s, then 503)"
    )
