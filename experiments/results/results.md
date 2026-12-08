# Outage experiment results

- Command: `python -m experiments.outage --repeats 3`
- Date (UTC): 2026-12-08 05:01
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Workload: each client loops GET /ok with 80-120 ms think time between logical calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget |
|---|---|---|---|---|---|---|
| logical calls | 7,604 (7,500-7,658) | 6,611 (6,549-6,660) | 7,237 (7,207-7,255) | 7,312 (7,290-7,346) | 9,342 (9,311-9,364) | 8,125 (8,113-8,132) |
| successful calls | 7,278 (7,197-7,330) | 6,561 (6,499-6,610) | 7,107 (7,073-7,128) | 7,146 (7,128-7,175) | 7,009 (6,953-7,041) | 7,250 (7,227-7,292) |
| failed calls | 326 (303-352) | 50 | 130 (127-134) | 166 (162-171) | 2,334 (2,311-2,358) | 874 (821-902) |
| server requests received | 14,258 (13,596-14,833) | 7,111 (7,049-7,160) | 8,081 (8,066-8,091) | 8,282 (8,253-8,320) | 7,432 (7,379-7,462) | 8,913 (8,899-8,925) |
| retry amplification (server req / logical call) | 1.87 (1.81-1.94) | 1.08 (1.07-1.08) | 1.12 (1.11-1.12) | 1.13 | 0.80 (0.79-0.80) | 1.10 |
| server requests during outage window | 6,976 (6,393-7,517) | 550 | 974 (957-993) | 1,137 (1,125-1,146) | 425 (424-427) | 1,663 (1,611-1,692) |
| peak server req/s during outage (250 ms buckets) | 1,576 (1,504-1,640) | 400 | 591 (556-612) | 577 (556-600) | 572 (560-584) | 571 (552-584) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 | 2 (1-2) | 2 |
| latency p95, all calls (ms) | 85 (25-203) | 8 (7-9) | 7 (6-9) | 8 (8-9) | 4 (3-6) | 12 (8-15) |
| calls started during outage | 374 (350-400) | 100 | 172 (162-178) | 215 (211-218) | 2,114 (2,111-2,116) | 881 (827-908) |
| of those, failed | 326 (303-352) | 50 | 124 (114-130) | 166 (162-171) | 2,113 (2,109-2,116) | 874 (821-902) |
| latency p95, calls started during outage (ms) | 700 (597-799) | 3,150 (3,120-3,200) | 2,390 (2,372-2,402) | 1,877 (1,832-1,908) | 2 | 1,286 (1,271-1,311) |
| latency max, calls started during outage (ms) | 709 (604-810) | 3,155 (3,123-3,206) | 2,751 (2,564-2,882) | 1,997 (1,990-2,001) | 1,281 (1,206-1,368) | 2,000 (1,990-2,011) |
| first success after outage end (ms) | 16 (15-19) | 1,349 (1,329-1,384) | 8 (6-12) | 6 (4-8) | 17 (10-22) | 4 (2-7) |
| recovery time to 90% of baseline success rate (ms) | 0 | 1,583 (1,500-1,750) | 833 (500-1,250) | 583 (500-750) | 1,083 (1,000-1,250) | 0 |

## Configs

- **naive**: fixed 10 ms delay, no jitter, up to 20 attempts, no deadline
- **backoff-no-jitter**: exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline
- **backoff-full-jitter**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline
- **resilient**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, 2 s deadline, 15 req/s token bucket (burst 5) per client
- **resilient+breaker**: resilient + circuit breaker per client (opens after 5 failures, 1 s cool-off)
- **resilient+budget**: resilient + retry budget per client (20% of calls + 3, 10 s window)

## Caveats

- Client and server run on the same machine, so they compete for CPU and there is no network latency or variance. Absolute numbers are not production numbers.
- The server is a single uvicorn process answering 503 from middleware during the outage; a failing real service is usually slower and more expensive per request.
- Recovery time is measured on client-side completions bucketed at 250 ms.
