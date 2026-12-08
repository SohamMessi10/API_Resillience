"""Outage experiment: how much load do different retry strategies put on a failing server?

Run from the repository root:

    python -m experiments.outage                 # defaults: C=50, T=20 s, outage 5-10 s
    python -m experiments.outage --repeats 3     # what the committed results used

It starts the mock server with uvicorn in a subprocess on 127.0.0.1 (real
sockets, not the in-process ASGI transport), then for each client config:
resets the server, schedules an outage window on the server's clock, runs C
concurrent clients making GET /ok calls in a loop for T seconds, and reads the
server's own request counts and 250 ms timeline.

Writes experiments/results/{results.json,results.md,chart.png}; raw per-call
records go to experiments/results/raw/ (git-ignored).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import os
import platform
import random
import socket
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from resilab import (
    CircuitBreaker,
    ResilabError,
    ResilientClient,
    RetryBudget,
    RetryPolicy,
    TokenBucket,
    attempt_history,
)

RESULTS_DIR = Path(__file__).parent / "results"
BUCKET_MS = 250


@dataclass(frozen=True)
class ClientConfig:
    name: str
    description: str
    policy: Callable[[random.Random], RetryPolicy]
    attempt_timeout: float
    deadline: float | None
    bucket: tuple[float, float] | None  # (rate per second, capacity) per client
    breaker: tuple[int, float] | None = None  # (failure_threshold, recovery_timeout)
    budget: tuple[float, int] | None = None  # (ratio, min_retries) over a 10 s window
    # Failure-rate rule on top of ``breaker``: (rate threshold, minimum calls, window s).
    breaker_rate: tuple[float, int, float] | None = None


CONFIGS: list[ClientConfig] = [
    ClientConfig(
        name="naive",
        description="fixed 10 ms delay, no jitter, up to 20 attempts, no deadline",
        policy=lambda rng: RetryPolicy(
            max_attempts=20, base_delay=0.01, multiplier=1.0, jitter="none", rng=rng
        ),
        attempt_timeout=10.0,
        deadline=None,
        bucket=None,
    ),
    ClientConfig(
        name="backoff-no-jitter",
        description="exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline",
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="none", rng=rng),
        attempt_timeout=10.0,
        deadline=None,
        bucket=None,
    ),
    ClientConfig(
        name="backoff-full-jitter",
        description="exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline",
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=10.0,
        deadline=None,
        bucket=None,
    ),
    ClientConfig(
        name="resilient",
        description=(
            "exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, "
            "2 s deadline, 15 req/s token bucket (burst 5) per client"
        ),
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=2.0,
        deadline=2.0,
        bucket=(15.0, 5.0),
    ),
    ClientConfig(
        name="resilient+breaker",
        description="resilient + circuit breaker per client (opens after 5 failures, 1 s cool-off)",
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=2.0,
        deadline=2.0,
        bucket=(15.0, 5.0),
        breaker=(5, 1.0),
    ),
    ClientConfig(
        name="resilient+budget",
        description="resilient + retry budget per client (20% of calls + 3, 10 s window)",
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=2.0,
        deadline=2.0,
        bucket=(15.0, 5.0),
        budget=(0.2, 3),
    ),
    ClientConfig(
        name="resilient+breaker+budget",
        description="resilient + the breaker and the retry budget above, together",
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=2.0,
        deadline=2.0,
        bucket=(15.0, 5.0),
        breaker=(5, 1.0),
        budget=(0.2, 3),
    ),
    ClientConfig(
        name="resilient+breaker+0.25s-timeout",
        description=(
            "resilient + breaker, with a 0.25 s per-attempt timeout instead of 2 s, so a "
            "slow failure is counted after 0.25 s"
        ),
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=0.25,
        deadline=2.0,
        bucket=(15.0, 5.0),
        breaker=(5, 1.0),
    ),
    ClientConfig(
        name="resilient+rate-breaker",
        description=(
            "resilient + breaker that also opens when half of the last 2 s of calls "
            "failed (at least 10 calls)"
        ),
        policy=lambda rng: RetryPolicy(max_attempts=6, base_delay=0.1, jitter="full", rng=rng),
        attempt_timeout=2.0,
        deadline=2.0,
        bucket=(15.0, 5.0),
        breaker=(5, 1.0),
        breaker_rate=(0.5, 10, 2.0),
    ),
]


@dataclass(frozen=True)
class Workload:
    """How each simulated client issues logical calls.

    closed: one call at a time, 80-120 ms think time after each (a call that
        fails fast just means the next one starts sooner).
    open: calls arrive as a Poisson process at ``rate`` per second regardless
        of how earlier calls are doing, like independent users. A client with
        ``max_in_flight`` calls outstanding sheds new arrivals (recorded with
        outcome "shed", never sent).
    """

    kind: str = "closed"
    rate: float = 8.0
    max_in_flight: int = 20

    def describe(self) -> str:
        if self.kind == "open":
            return (
                f"open loop: each client issues GET /ok as a Poisson process at "
                f"{self.rate:g} calls/s, at most {self.max_in_flight} in flight "
                f"(arrivals beyond that are shed)."
            )
        return "closed loop: each client loops GET /ok with 80-120 ms think time between calls."


@dataclass(frozen=True)
class CallRecord:
    start: float  # seconds since the run's t0
    end: float
    ok: bool
    attempts: int
    outcome: str  # "200", "503", "DeadlineExceeded", ...


# --------------------------------------------------------------------------- server


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@contextlib.contextmanager
def run_server(port: int) -> Iterator[str]:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "mock_server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
            "--no-access-log",
        ],
        cwd=Path(__file__).resolve().parent.parent,
    )
    try:
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                if httpx.get(f"{url}/ok", timeout=0.5).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("mock server did not start")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# --------------------------------------------------------------------------- workload


def make_breaker(cfg: ClientConfig) -> CircuitBreaker | None:
    if cfg.breaker is None:
        return None
    if cfg.breaker_rate is None:
        return CircuitBreaker(*cfg.breaker)
    rate, minimum_calls, window = cfg.breaker_rate
    return CircuitBreaker(
        *cfg.breaker, failure_rate_threshold=rate, minimum_calls=minimum_calls, window=window
    )


async def one_call(client: ResilientClient, t0: float) -> CallRecord:
    """Make one logical GET /ok call and record how it ended."""
    start = time.monotonic()
    try:
        response = await client.get("/ok")
        ok = response.status_code == 200
        attempts = len(attempt_history(response))
        outcome = str(response.status_code)
    except ResilabError as exc:
        ok, attempts, outcome = False, exc.attempts, type(exc).__name__
    except httpx.HTTPError as exc:
        ok, attempts, outcome = False, 1, type(exc).__name__
    end = time.monotonic()
    return CallRecord(start - t0, end - t0, ok, attempts, outcome)


async def worker(
    index: int,
    cfg: ClientConfig,
    base_url: str,
    clock_start: list[float],
    built: asyncio.Barrier,
    go: asyncio.Event,
    duration: float,
    seed: int,
    records: list[CallRecord],
    workload: Workload,
) -> None:
    rng = random.Random(seed * 100_003 + index)
    policy = cfg.policy(random.Random(rng.random()))
    limiter = TokenBucket(*cfg.bucket) if cfg.bucket else None
    async with ResilientClient(
        base_url=base_url,
        policy=policy,
        attempt_timeout=cfg.attempt_timeout,
        deadline=cfg.deadline,
        rate_limiter=limiter,
        circuit_breaker=make_breaker(cfg),
        retry_budget=RetryBudget(*cfg.budget) if cfg.budget else None,
    ) as client:
        # Building an httpx client is not free (SSL context); do it before the
        # clock starts so setup cost does not show up as missing load.
        await built.wait()
        await go.wait()
        t0 = clock_start[0]
        await asyncio.sleep(rng.uniform(0, 0.1))  # clients do not start in lockstep
        if workload.kind == "open":
            await open_loop(client, t0, duration, rng, records, workload)
            return
        while time.monotonic() - t0 < duration:
            records.append(await one_call(client, t0))
            await asyncio.sleep(rng.uniform(0.08, 0.12))  # think time between calls


async def open_loop(
    client: ResilientClient,
    t0: float,
    duration: float,
    rng: random.Random,
    records: list[CallRecord],
    workload: Workload,
) -> None:
    in_flight: set[asyncio.Task[None]] = set()

    async def call() -> None:
        records.append(await one_call(client, t0))

    next_at = time.monotonic()
    while True:
        next_at += rng.expovariate(workload.rate)
        if next_at - t0 >= duration:
            break
        await asyncio.sleep(max(0.0, next_at - time.monotonic()))
        if len(in_flight) >= workload.max_in_flight:
            now = time.monotonic() - t0
            records.append(CallRecord(now, now, False, 0, "shed"))
            continue
        task = asyncio.create_task(call())
        in_flight.add(task)
        task.add_done_callback(in_flight.discard)
    if in_flight:
        await asyncio.gather(*in_flight)


async def run_config(
    cfg: ClientConfig,
    base_url: str,
    clients: int,
    duration: float,
    outage: tuple[float, float],
    seed: int,
    outage_mode: str = "fast",
    slow_delay: float = 1.0,
    workload: Workload | None = None,
    failure_rate: float = 1.0,
) -> dict[str, Any]:
    workload = workload or Workload()
    async with httpx.AsyncClient(base_url=base_url) as admin:
        records: list[CallRecord] = []
        clock_start: list[float] = []
        built, go = asyncio.Barrier(clients + 1), asyncio.Event()
        tasks = [
            asyncio.create_task(
                worker(i, cfg, base_url, clock_start, built, go, duration, seed, records, workload)
            )
            for i in range(clients)
        ]
        await built.wait()  # every worker has built its client
        await admin.post("/admin/reset")
        clock_start.append(time.monotonic())
        await admin.post(
            "/admin/outage",
            json={
                "start_in_s": outage[0],
                "duration_s": outage[1] - outage[0],
                "mode": outage_mode,
                "slow_delay_s": slow_delay,
                "failure_rate": failure_rate,
            },
        )
        go.set()
        await asyncio.gather(*tasks)
        wall = time.monotonic() - clock_start[0]
        stats = (await admin.get("/admin/stats")).json()
        timeline = (await admin.get("/admin/timeline", params={"bucket_ms": BUCKET_MS})).json()
    return summarize(cfg, records, stats, timeline["buckets"], outage, wall)


# --------------------------------------------------------------------------- metrics


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def recovery_time(records: list[CallRecord], outage: tuple[float, float]) -> float | None:
    """Seconds after the outage ends until the success rate is back.

    Calls are bucketed by end time (250 ms). Baseline = successes per bucket
    before the outage. Recovery = first bucket after the outage end whose
    successes reach 90% of baseline.
    """
    width = BUCKET_MS / 1000
    pre = [r for r in records if 1.0 <= r.end < outage[0] and r.ok]
    if not pre:
        return None
    baseline = len(pre) / ((outage[0] - 1.0) / width)
    per_bucket: dict[int, int] = {}
    for r in records:
        if r.ok and r.end >= outage[1]:
            per_bucket[int((r.end - outage[1]) // width)] = (
                per_bucket.get(int((r.end - outage[1]) // width), 0) + 1
            )
    for i in sorted(per_bucket):
        if per_bucket[i] >= 0.9 * baseline:
            return round(i * width, 3)
    return None


def summarize(
    cfg: ClientConfig,
    records: list[CallRecord],
    stats: dict[str, Any],
    buckets: list[dict[str, Any]],
    outage: tuple[float, float],
    wall: float,
) -> dict[str, Any]:
    logical = len(records)
    sent = sum(r.outcome != "shed" for r in records)
    ok = sum(r.ok for r in records)
    latencies = [r.end - r.start for r in records]
    during = [r for r in records if outage[0] <= r.start < outage[1]]
    outage_buckets = [b["total"] for b in buckets if outage[0] <= b["t"] < outage[1]]
    first_success_after = min(
        (r.end - outage[1] for r in records if r.ok and r.end >= outage[1]), default=None
    )
    outcomes: dict[str, int] = {}
    for r in records:
        if not r.ok:
            outcomes[r.outcome] = outcomes.get(r.outcome, 0) + 1
    return {
        "config": cfg.name,
        "description": cfg.description,
        "wall_s": round(wall, 3),
        "logical_calls": logical,
        "successful_calls": ok,
        "failed_calls": logical - ok,
        "failure_outcomes": outcomes,
        "shed_calls": outcomes.get("shed", 0),
        "server_requests": stats["total"],
        "server_by_status": stats["by_status"],
        # Shed calls never reached the server, so they are not in the denominator.
        "retry_amplification": round(stats["total"] / sent, 3) if sent else None,
        "outage_server_requests": sum(outage_buckets),
        "outage_peak_rps": max(outage_buckets, default=0) * (1000 // BUCKET_MS),
        "calls_started_in_outage": len(during),
        "latency_p50_s": _r(percentile(latencies, 0.50)),
        "latency_p95_s": _r(percentile(latencies, 0.95)),
        "latency_max_s": _r(max(latencies, default=None)),
        "outage_latency_p95_s": _r(percentile([r.end - r.start for r in during], 0.95)),
        "outage_latency_max_s": _r(max((r.end - r.start for r in during), default=None)),
        "outage_failed_calls": sum(not r.ok for r in during),
        "first_success_after_outage_s": _r(first_success_after),
        "recovery_time_s": recovery_time(records, outage),
        "timeline": [{"t": b["t"], "total": b["total"]} for b in buckets],
        "_records": records,
    }


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


# --------------------------------------------------------------------------- reporting


def machine_info() -> dict[str, Any]:
    cpu = platform.processor() or platform.machine()
    with contextlib.suppress(OSError):
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    if sys.platform == "darwin":
        with contextlib.suppress(Exception):
            cpu = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip()
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "httpx": httpx.__version__,
    }


METRIC_ROWS = [
    ("logical_calls", "logical calls"),
    ("successful_calls", "successful calls"),
    ("failed_calls", "failed calls"),
    ("shed_calls", "of those, shed by the in-flight cap (never sent)"),
    ("server_requests", "server requests received"),
    ("retry_amplification", "retry amplification (server req / logical call sent)"),
    ("outage_server_requests", "server requests during outage window"),
    ("outage_peak_rps", "peak server req/s during outage (250 ms buckets)"),
    ("latency_p50_s", "latency p50, all calls (ms)"),
    ("latency_p95_s", "latency p95, all calls (ms)"),
    ("calls_started_in_outage", "calls started during outage"),
    ("outage_failed_calls", "of those, failed"),
    ("outage_latency_p95_s", "latency p95, calls started during outage (ms)"),
    ("outage_latency_max_s", "latency max, calls started during outage (ms)"),
    ("first_success_after_outage_s", "first success after outage end (ms)"),
    ("recovery_time_s", "recovery time to 90% of baseline success rate (ms)"),
]


def aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, _ in METRIC_ROWS:
        values = [r[key] for r in runs if r[key] is not None]
        out[key] = {
            "mean": round(statistics.fmean(values), 4) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
            "n": len(values),
        }
    return out


def fmt(key: str, cell: dict[str, Any]) -> str:
    """Seconds are shown as whole milliseconds, ratios with 2 decimals, counts as integers."""
    if cell["mean"] is None:
        return "n/a"
    if key.endswith("_s"):
        scale, pattern = 1000.0, "{:,.0f}"
    elif key == "retry_amplification":
        scale, pattern = 1.0, "{:.2f}"
    else:
        scale, pattern = 1.0, "{:,.0f}"
    text = pattern.format(cell["mean"] * scale)
    lo, hi = (pattern.format(cell[k] * scale) for k in ("min", "max"))
    if cell["n"] > 1 and lo != hi:
        text += f" ({lo}-{hi})"
    return text


def outage_line(meta: dict[str, Any]) -> str:
    if meta.get("outage_mode") == "slow":
        line = f"- Outage mode: slow (each request held {meta['slow_delay_s']:g} s, then 503)"
    else:
        line = "- Outage mode: fast (503 at once)"
    rate = meta.get("outage_failure_rate", 1.0)
    if rate < 1:
        line += f"; intermittent: {rate:.0%} of requests fail, the rest succeed"
    return line


def server_caveat(meta: dict[str, Any]) -> str:
    if meta.get("outage_mode") == "slow":
        return (
            "- The server is a single uvicorn process. During the outage its middleware holds "
            f"each request {meta['slow_delay_s']:g} s on an asyncio sleep, then answers 503; "
            "the held requests cost the server almost no CPU, unlike a real overloaded service."
        )
    return (
        "- The server is a single uvicorn process answering 503 from middleware during the "
        "outage; a failing real service is usually slower and more expensive per request."
    )


def write_markdown(meta: dict[str, Any], summary: dict[str, Any], path: Path) -> None:
    names = list(summary)
    lines = [
        "# Outage experiment results",
        "",
        f"- Command: `{meta['command']}`",
        f"- Date (UTC): {meta['date_utc']}",
        f"- Machine: {meta['machine']['platform']}, {meta['machine']['cpu']}, "
        f"{meta['machine']['logical_cpus']} logical CPUs, Python {meta['machine']['python']}",
        f"- Clients C={meta['clients']}, duration T={meta['duration_s']} s, outage "
        f"{meta['outage_s'][0]}-{meta['outage_s'][1]} s, seed {meta['seed']}, "
        f"repeats {meta['repeats']}",
        outage_line(meta),
        "- Workload: " + meta.get("workload_description", Workload().describe()),
        "- Values are the mean over repeats; (min-max) shown when repeats differ.",
        "",
        "| metric | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for key, label in METRIC_ROWS:
        lines.append(f"| {label} | " + " | ".join(fmt(key, summary[n][key]) for n in names) + " |")
    lines += ["", "## Configs", ""]
    for cfg in CONFIGS:
        if cfg.name in summary:
            lines.append(f"- **{cfg.name}**: {cfg.description}")
    lines += [
        "",
        "## Caveats",
        "",
        "- Client and server run on the same machine, so they compete for CPU and there is "
        "no network latency or variance. Absolute numbers are not production numbers.",
        server_caveat(meta),
        "- Recovery time is measured on client-side completions bucketed at 250 ms.",
        "",
    ]
    path.write_text("\n".join(lines))


def plot(meta: dict[str, Any], runs: dict[str, list[dict[str, Any]]], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # Small multiples: every panel is titled with its config, so colour carries
    # no identity. One series colour (reference palette slot 1) for all panels
    # keeps them comparable and removes any cap on the number of configs.
    color = "#257de0"
    text, text2, grid, shade = "#191919", "#666666", "#e5e5e5", "#efefef"

    names = list(runs)
    fig, axes = plt.subplots(
        len(names),
        1,
        figsize=(9, 2.1 * len(names) + 0.8),
        sharex=True,
        sharey=True,
        squeeze=False,
    )
    axes = axes[:, 0]
    ymax = max(b["total"] for rs in runs.values() for b in rs[0]["timeline"]) * 4 * 1.1
    for ax, name in zip(axes, names, strict=True):
        timeline = runs[name][0]["timeline"]
        xs = [b["t"] for b in timeline]
        ys = [b["total"] * (1000 / BUCKET_MS) for b in timeline]
        ax.axvspan(*meta["outage_s"], color=shade, zorder=0, lw=0)
        ax.step(xs, ys, where="post", color=color, lw=2, solid_joinstyle="round")
        ax.set_ylim(0, ymax)
        ax.grid(axis="y", color=grid, lw=1)
        ax.set_axisbelow(True)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(grid)
        ax.tick_params(colors=text2, labelsize=9, length=0)
        amp = runs[name][0]["retry_amplification"]
        ax.set_title(
            f"{name}  ·  amplification {amp:.2f}x", loc="left", color=text, fontsize=10, pad=4
        )
    axes[0].text(
        sum(meta["outage_s"]) / 2,
        ymax * 0.97,
        "outage",
        ha="center",
        va="top",
        color=text2,
        fontsize=9,
    )
    axes[-1].set_xlabel("seconds since start of run", color=text2, fontsize=9)
    fig.supylabel("server requests / s (250 ms buckets)", color=text2, fontsize=9)
    fig.suptitle(
        f"Server load during a {meta['outage_s'][1] - meta['outage_s'][0]:g} s outage, "
        f"{meta['clients']} clients (repeat 1 of {meta['repeats']})",
        color=text,
        fontsize=12,
        x=0.02,
        ha="left",
    )
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)


# --------------------------------------------------------------------------- main


async def main_async(args: argparse.Namespace) -> None:
    outage = (args.outage_start, args.outage_end)
    selected = [c for c in CONFIGS if not args.only or c.name in args.only]
    runs: dict[str, list[dict[str, Any]]] = {c.name: [] for c in selected}
    workload = Workload(args.workload, args.rate, args.max_in_flight)
    with run_server(args.port or free_port()) as url:
        for rep in range(args.repeats):
            for cfg in selected:
                result = await run_config(
                    cfg,
                    url,
                    args.clients,
                    args.duration,
                    outage,
                    args.seed + rep,
                    outage_mode=args.outage_mode,
                    slow_delay=args.slow_delay,
                    workload=workload,
                    failure_rate=args.outage_failure_rate,
                )
                runs[cfg.name].append(result)
                print(
                    f"[repeat {rep + 1}/{args.repeats}] {cfg.name:32s} "
                    f"calls={result['logical_calls']:5d} ok={result['successful_calls']:5d} "
                    f"server={result['server_requests']:6d} "
                    f"amp={result['retry_amplification']:.2f} "
                    f"p95={result['latency_p95_s']:.3f}s "
                    f"recovery={result['recovery_time_s']}",
                    flush=True,
                )
                await asyncio.sleep(1.0)

    meta = {
        "command": "python -m experiments.outage " + " ".join(sys.argv[1:]),
        "date_utc": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M"),
        "machine": machine_info(),
        "clients": args.clients,
        "duration_s": args.duration,
        "outage_s": list(outage),
        "seed": args.seed,
        "repeats": args.repeats,
        "bucket_ms": BUCKET_MS,
        "workload": workload.kind,
        "workload_description": workload.describe(),
        "rate_per_client": workload.rate if workload.kind == "open" else None,
        "max_in_flight": workload.max_in_flight if workload.kind == "open" else None,
        "outage_mode": args.outage_mode,
        "outage_failure_rate": args.outage_failure_rate,
        "slow_delay_s": args.slow_delay if args.outage_mode == "slow" else None,
    }
    out = Path(args.out)
    (out / "raw").mkdir(parents=True, exist_ok=True)
    raw = {
        name: [[r.__dict__ for r in run.pop("_records")] for run in rs] for name, rs in runs.items()
    }
    (out / "raw" / "calls.json").write_text(json.dumps(raw))
    summary = {name: aggregate(rs) for name, rs in runs.items()}
    (out / "results.json").write_text(
        json.dumps({"meta": meta, "summary": summary, "runs": runs}, indent=1) + "\n"
    )
    write_markdown(meta, summary, out / "results.md")
    plot(meta, runs, out / "chart.png")
    print(f"wrote {out}/results.json, results.md, chart.png")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--outage-start", type=float, default=5.0)
    parser.add_argument("--outage-end", type=float, default=10.0)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--only", nargs="*", help="run only these config names")
    parser.add_argument("--out", default=str(RESULTS_DIR))
    parser.add_argument(
        "--outage-mode",
        choices=["fast", "slow"],
        default="fast",
        help="fast: 503 at once; slow: hold each request --slow-delay seconds, then 503",
    )
    parser.add_argument("--slow-delay", type=float, default=1.0)
    parser.add_argument(
        "--outage-failure-rate",
        type=float,
        default=1.0,
        help="share of requests that fail during the outage (below 1: intermittent)",
    )
    parser.add_argument("--workload", choices=["closed", "open"], default="closed")
    parser.add_argument(
        "--rate", type=float, default=8.0, help="open loop: calls per second per client"
    )
    parser.add_argument(
        "--max-in-flight", type=int, default=20, help="open loop: per-client concurrency cap"
    )
    args = parser.parse_args()
    if args.rate <= 0 or args.max_in_flight < 1:
        parser.error("--rate must be > 0 and --max-in-flight >= 1")
    if not 0 < args.outage_failure_rate <= 1:
        parser.error("--outage-failure-rate must be in (0, 1]")
    if args.slow_delay < 0:
        parser.error("--slow-delay must be >= 0")
    if not 0 <= args.outage_start < args.outage_end <= args.duration:
        parser.error("need 0 <= outage-start < outage-end <= duration")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
