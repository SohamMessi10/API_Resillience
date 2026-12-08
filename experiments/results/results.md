# Outage experiment results

- Command: `python -m experiments.outage --repeats 3`
- Date (UTC): 2026-12-08 05:50
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Outage mode: fast (503 at once)
- Workload: closed loop: each client loops GET /ok with 80-120 ms think time between calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget | resilient+breaker+budget |
|---|---|---|---|---|---|---|---|
| logical calls | 7,701 (7,632-7,742) | 6,739 (6,728-6,746) | 7,333 (7,294-7,373) | 7,372 (7,288-7,427) | 9,414 (9,342-9,471) | 8,215 (8,188-8,243) | 9,448 (9,415-9,465) |
| successful calls | 7,345 (7,326-7,364) | 6,689 (6,678-6,696) | 7,201 (7,165-7,240) | 7,205 (7,122-7,256) | 7,077 (7,051-7,113) | 7,324 (7,308-7,348) | 7,113 (7,108-7,117) |
| failed calls | 355 (306-382) | 50 | 132 (129-133) | 166 (162-171) | 2,337 (2,274-2,378) | 891 (880-899) | 2,335 (2,298-2,357) |
| of those, shed by the in-flight cap (never sent) | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| server requests received | 14,921 (13,856-15,511) | 7,239 (7,228-7,246) | 8,184 (8,130-8,235) | 8,342 (8,262-8,398) | 7,502 (7,478-7,539) | 9,015 (8,982-9,044) | 7,536 (7,533-7,538) |
| retry amplification (server req / logical call sent) | 1.94 (1.82-2.01) | 1.07 | 1.12 (1.11-1.12) | 1.13 | 0.80 (0.79-0.80) | 1.10 | 0.80 |
| server requests during outage window | 7,572 (6,523-8,167) | 552 (551-553) | 984 (965-998) | 1,136 (1,127-1,141) | 425 (422-428) | 1,691 (1,672-1,704) | 425 (423-426) |
| peak server req/s during outage (250 ms buckets) | 1,647 (1,440-1,772) | 408 (404-412) | 585 (572-604) | 575 (564-596) | 573 (564-584) | 581 (572-588) | 579 (568-596) |
| latency p50, all calls (ms) | 2 (1-2) | 2 (1-2) | 2 (1-2) | 2 | 1 (1-2) | 2 | 1 |
| latency p95, all calls (ms) | 302 (13-448) | 4 (3-4) | 4 (3-4) | 5 (4-6) | 4 (3-4) | 6 (4-7) | 3 |
| calls started during outage | 399 (351-425) | 100 (100-101) | 179 (176-180) | 213 (211-215) | 2,111 (2,102-2,116) | 895 (885-902) | 2,113 (2,101-2,125) |
| of those, failed | 355 (306-382) | 50 | 131 (129-133) | 166 (162-171) | 2,111 (2,102-2,116) | 891 (880-899) | 2,113 (2,101-2,125) |
| latency p95, calls started during outage (ms) | 634 (564-765) | 3,119 (3,118-3,121) | 2,392 (2,375-2,408) | 1,888 (1,850-1,910) | 2 | 1,287 (1,263-1,324) | 1 (1-2) |
| latency max, calls started during outage (ms) | 644 (575-773) | 3,124 (3,120-3,128) | 2,678 (2,561-2,879) | 1,997 (1,989-2,001) | 1,276 (1,192-1,367) | 1,995 (1,986-2,000) | 1,274 (1,192-1,364) |
| first success after outage end (ms) | 11 (10-13) | 1,329 (1,323-1,335) | 6 (4-8) | 6 (4-9) | 39 (20-54) | 7 (5-8) | 26 (15-45) |
| recovery time to 90% of baseline success rate (ms) | 0 | 1,500 | 750 (500-1,000) | 583 (500-750) | 917 (750-1,000) | 0 | 917 (750-1,000) |

## Configs

- **naive**: fixed 10 ms delay, no jitter, up to 20 attempts, no deadline
- **backoff-no-jitter**: exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline
- **backoff-full-jitter**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline
- **resilient**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, 2 s deadline, 15 req/s token bucket (burst 5) per client
- **resilient+breaker**: resilient + circuit breaker per client (opens after 5 failures, 1 s cool-off)
- **resilient+budget**: resilient + retry budget per client (20% of calls + 3, 10 s window)
- **resilient+breaker+budget**: resilient + the breaker and the retry budget above, together

## Caveats

- Client and server run on the same machine, so they compete for CPU and there is no network latency or variance. Absolute numbers are not production numbers.
- The server is a single uvicorn process answering 503 from middleware during the outage; a failing real service is usually slower and more expensive per request.
- Recovery time is measured on client-side completions bucketed at 250 ms.
