# Outage experiment results

- Command: `python -m experiments.outage --repeats 3`
- Date (UTC): 2026-12-08 04:43
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Workload: each client loops GET /ok with 80-120 ms think time between logical calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient |
|---|---|---|---|---|
| logical calls | 7,590 (7,515-7,678) | 6,657 (6,618-6,724) | 7,219 (7,190-7,261) | 7,245 (7,239-7,253) |
| successful calls | 7,277 (7,194-7,367) | 6,607 (6,568-6,674) | 7,088 (7,062-7,128) | 7,079 (7,074-7,082) |
| failed calls | 313 (307-321) | 50 | 131 (128-133) | 166 (162-171) |
| server requests received | 13,945 (13,746-14,146) | 7,157 (7,118-7,224) | 8,068 (8,027-8,122) | 8,213 (8,206-8,224) |
| retry amplification (server req / logical call) | 1.84 (1.81-1.85) | 1.07 (1.07-1.08) | 1.12 | 1.13 |
| server requests during outage window | 6,664 (6,471-6,778) | 551 | 981 (968-995) | 1,133 (1,129-1,139) |
| peak server req/s during outage (250 ms buckets) | 1,529 (1,496-1,572) | 404 | 569 (532-608) | 567 (560-572) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 |
| latency p95, all calls (ms) | 21 (7-29) | 8 (4-13) | 8 (5-10) | 16 (13-19) |
| calls started during outage | 352 (350-354) | 100 | 178 (176-180) | 213 (211-215) |
| of those, failed | 313 (307-321) | 50 | 131 (128-133) | 166 (162-171) |
| latency p95, calls started during outage (ms) | 745 (692-825) | 3,131 (3,123-3,139) | 2,398 (2,390-2,411) | 1,890 (1,868-1,910) |
| latency max, calls started during outage (ms) | 753 (701-830) | 3,136 (3,127-3,142) | 2,689 (2,567-2,880) | 2,016 (2,001-2,046) |
| first success after outage end (ms) | 13 (12-13) | 1,346 (1,333-1,355) | 4 (4-5) | 7 (4-10) |
| recovery time to 90% of baseline success rate (ms) | 0 | 1,500 | 833 (750-1,000) | 583 (500-750) |

## Configs

- **naive**: fixed 10 ms delay, no jitter, up to 20 attempts, no deadline
- **backoff-no-jitter**: exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline
- **backoff-full-jitter**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline
- **resilient**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, 2 s deadline, 15 req/s token bucket (burst 5) per client

## Caveats

- Client and server run on the same machine, so they compete for CPU and there is no network latency or variance. Absolute numbers are not production numbers.
- The server is a single uvicorn process answering 503 from middleware during the outage; a failing real service is usually slower and more expensive per request.
- Recovery time is measured on client-side completions bucketed at 250 ms.
