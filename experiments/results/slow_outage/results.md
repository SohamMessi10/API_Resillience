# Outage experiment results

- Command: `python -m experiments.outage --repeats 3 --outage-mode slow --slow-delay 1.0 --out experiments/results/slow_outage`
- Date (UTC): 2026-12-08 06:14
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Outage mode: slow (each request held 1 s, then 503)
- Workload: closed loop: each client loops GET /ok with 80-120 ms think time between calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget | resilient+breaker+budget |
|---|---|---|---|---|---|---|---|
| logical calls | 7,271 (7,239-7,318) | 7,064 (7,009-7,094) | 6,805 (6,763-6,872) | 7,263 (7,221-7,286) | 7,249 (7,200-7,300) | 7,280 (7,279-7,282) | 7,301 (7,296-7,311) |
| successful calls | 7,271 (7,239-7,318) | 7,064 (7,009-7,094) | 6,805 (6,763-6,872) | 7,163 (7,121-7,186) | 6,630 (6,590-6,676) | 7,180 (7,179-7,182) | 6,684 (6,673-6,690) |
| failed calls | 0 | 0 | 0 | 100 | 619 (610-624) | 100 | 617 (607-623) |
| of those, shed by the in-flight cap (never sent) | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| server requests received | 7,521 (7,489-7,568) | 7,264 (7,209-7,294) | 7,041 (7,003-7,103) | 7,413 (7,371-7,436) | 6,880 (6,840-6,926) | 7,430 (7,429-7,432) | 6,934 (6,923-6,940) |
| retry amplification (server req / logical call sent) | 1.03 | 1.03 | 1.03 | 1.02 | 0.95 | 1.02 | 0.95 |
| server requests during outage window | 251 (251-252) | 202 (201-203) | 236 (231-240) | 252 (250-254) | 251 (250-252) | 250 (250-251) | 251 (250-252) |
| peak server req/s during outage (250 ms buckets) | 205 (204-208) | 207 (204-212) | 203 (200-204) | 207 (200-216) | 205 (200-208) | 201 (200-204) | 204 (200-208) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| latency p95, all calls (ms) | 4 (3-5) | 4 (3-4) | 4 (4-5) | 6 (5-6) | 6 (6-7) | 5 (4-6) | 5 (4-6) |
| calls started during outage | 50 | 50 | 50 (50-51) | 150 (150-151) | 150 | 150 | 150 |
| of those, failed | 0 | 0 | 0 | 100 | 150 | 100 | 150 |
| latency p95, calls started during outage (ms) | 5,099 (5,069-5,152) | 5,523 (5,518-5,529) | 7,236 (7,165-7,288) | 2,002 | 2,001 (2,001-2,002) | 2,002 (2,001-2,002) | 2,002 |
| latency max, calls started during outage (ms) | 5,100 (5,071-5,154) | 5,525 (5,522-5,531) | 7,404 (7,348-7,459) | 2,003 (2,003-2,004) | 2,003 (2,002-2,003) | 2,003 (2,002-2,004) | 2,003 (2,002-2,004) |
| first success after outage end (ms) | 75 (72-78) | 524 (522-525) | 17 (3-34) | 214 (194-228) | 1,243 (1,216-1,292) | 206 (195-226) | 1,209 (1,197-1,228) |
| recovery time to 90% of baseline success rate (ms) | 250 | 500 | 2,083 (2,000-2,250) | 417 (250-500) | 1,333 (1,250-1,500) | 250 | 1,500 |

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
- The server is a single uvicorn process. During the outage its middleware holds each request 1 s on an asyncio sleep, then answers 503; the held requests cost the server almost no CPU, unlike a real overloaded service.
- Recovery time is measured on client-side completions bucketed at 250 ms.
