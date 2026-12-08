# Outage experiment results

- Command: `python -m experiments.outage --repeats 3 --outage-mode slow --slow-delay 1.0 --out experiments/results/slow_outage`
- Date (UTC): 2026-12-08 06:25
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Outage mode: slow (each request held 1 s, then 503)
- Workload: closed loop: each client loops GET /ok with 80-120 ms think time between calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget | resilient+breaker+budget | resilient+breaker+0.25s-timeout |
|---|---|---|---|---|---|---|---|---|
| logical calls | 7,271 (7,247-7,294) | 7,058 (7,036-7,097) | 6,748 (6,636-6,841) | 7,286 (7,277-7,297) | 7,263 (7,191-7,318) | 7,262 (7,239-7,293) | 7,257 (7,220-7,298) | 8,611 (8,584-8,637) |
| successful calls | 7,271 (7,247-7,294) | 7,058 (7,036-7,097) | 6,748 (6,636-6,841) | 7,186 (7,177-7,197) | 6,641 (6,569-6,693) | 7,162 (7,139-7,193) | 6,635 (6,599-6,673) | 7,044 (7,031-7,059) |
| failed calls | 0 | 0 | 0 | 100 | 622 (619-625) | 100 | 622 (619-625) | 1,566 (1,541-1,580) |
| of those, shed by the in-flight cap (never sent) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| server requests received | 7,521 (7,497-7,544) | 7,258 (7,236-7,297) | 6,984 (6,876-7,072) | 7,436 (7,427-7,447) | 6,891 (6,819-6,943) | 7,412 (7,389-7,443) | 6,885 (6,849-6,923) | 7,394 (7,381-7,409) |
| retry amplification (server req / logical call sent) | 1.03 | 1.03 | 1.03 (1.03-1.04) | 1.02 | 0.95 | 1.02 | 0.95 | 0.86 |
| server requests during outage window | 252 (250-253) | 201 (200-201) | 239 (235-242) | 251 (250-252) | 251 (250-251) | 251 (250-253) | 252 (251-254) | 353 (352-353) |
| peak server req/s during outage (250 ms buckets) | 207 (200-212) | 203 (200-204) | 212 (204-216) | 204 (200-208) | 203 (200-204) | 205 (200-212) | 208 (204-216) | 211 (208-212) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| latency p95, all calls (ms) | 4 (4-5) | 4 (3-4) | 5 (4-7) | 5 | 5 (5-7) | 6 (5-6) | 6 (5-7) | 5 (4-5) |
| calls started during outage | 50 (50-51) | 50 | 50 (50-51) | 150 | 150 | 150 | 150 | 1,308 (1,278-1,324) |
| of those, failed | 0 | 0 | 0 | 100 | 150 | 100 | 150 | 1,307 (1,277-1,323) |
| latency p95, calls started during outage (ms) | 5,073 (5,069-5,078) | 5,527 (5,516-5,543) | 7,270 (7,165-7,395) | 2,002 | 2,002 | 2,002 (2,001-2,002) | 2,002 | 254 (253-255) |
| latency max, calls started during outage (ms) | 5,075 (5,072-5,080) | 5,541 (5,520-5,576) | 7,404 (7,347-7,460) | 2,003 | 2,004 (2,003-2,004) | 2,026 (2,002-2,073) | 2,004 (2,003-2,005) | 2,002 |
| first success after outage end (ms) | 76 (70-84) | 528 (523-532) | 16 (13-18) | 214 (208-221) | 1,214 (1,207-1,227) | 212 (211-214) | 1,206 (1,206-1,207) | 125 (94-160) |
| recovery time to 90% of baseline success rate (ms) | 250 | 583 (500-750) | 2,250 | 333 (250-500) | 1,417 (1,250-1,500) | 417 (250-500) | 1,250 | 750 |

## Configs

- **naive**: fixed 10 ms delay, no jitter, up to 20 attempts, no deadline
- **backoff-no-jitter**: exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline
- **backoff-full-jitter**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline
- **resilient**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, 2 s deadline, 15 req/s token bucket (burst 5) per client
- **resilient+breaker**: resilient + circuit breaker per client (opens after 5 failures, 1 s cool-off)
- **resilient+budget**: resilient + retry budget per client (20% of calls + 3, 10 s window)
- **resilient+breaker+budget**: resilient + the breaker and the retry budget above, together
- **resilient+breaker+0.25s-timeout**: resilient + breaker, with a 0.25 s per-attempt timeout instead of 2 s, so a slow failure is counted after 0.25 s

## Caveats

- Client and server run on the same machine, so they compete for CPU and there is no network latency or variance. Absolute numbers are not production numbers.
- The server is a single uvicorn process. During the outage its middleware holds each request 1 s on an asyncio sleep, then answers 503; the held requests cost the server almost no CPU, unlike a real overloaded service.
- Recovery time is measured on client-side completions bucketed at 250 ms.
