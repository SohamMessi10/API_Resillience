"""Pure metric helpers of the outage experiment (no server, no network)."""

import pytest

from experiments.outage import CallRecord, aggregate, percentile, recovery_time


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
    keys = [
        "logical_calls",
        "successful_calls",
        "failed_calls",
        "server_requests",
        "retry_amplification",
        "outage_server_requests",
        "outage_peak_rps",
        "latency_p50_s",
        "latency_p95_s",
        "first_success_after_outage_s",
        "recovery_time_s",
    ]
    runs = [dict.fromkeys(keys, 1.0), dict.fromkeys(keys, 3.0)]
    runs[1]["recovery_time_s"] = None
    agg = aggregate(runs)
    assert agg["server_requests"] == {"mean": 2.0, "min": 1.0, "max": 3.0, "n": 2}
    assert agg["recovery_time_s"] == {"mean": 1.0, "min": 1.0, "max": 1.0, "n": 1}
