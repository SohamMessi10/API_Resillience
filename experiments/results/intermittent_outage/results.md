# Outage experiment results

- Command: `python -m experiments.outage --repeats 3 --outage-failure-rate 0.6 --out experiments/results/intermittent_outage`
- Date (UTC): 2026-12-08 06:41
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Outage mode: fast (503 at once); intermittent: 60% of requests fail, the rest succeed
- Workload: closed loop: each client loops GET /ok with 80-120 ms think time between calls.
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget | resilient+breaker+budget | resilient+breaker+0.25s-timeout | resilient+rate-breaker |
|---|---|---|---|---|---|---|---|---|---|
| logical calls | 9,246 (9,142-9,320) | 7,684 (7,643-7,725) | 8,012 (7,991-8,052) | 8,034 (7,975-8,079) | 8,734 (8,634-8,820) | 8,673 (8,648-8,698) | 8,875 (8,819-8,944) | 8,583 (8,546-8,608) | 9,037 (9,008-9,073) |
| successful calls | 9,246 (9,142-9,320) | 7,673 (7,634-7,714) | 7,982 (7,960-8,020) | 8,001 (7,945-8,043) | 7,828 (7,803-7,852) | 8,188 (8,163-8,207) | 7,851 (7,820-7,870) | 7,790 (7,755-7,835) | 7,659 (7,634-7,697) |
| failed calls | 0 | 11 (9-12) | 30 (26-32) | 33 (30-36) | 906 (831-991) | 486 (481-491) | 1,024 (999-1,074) | 794 (761-829) | 1,378 (1,374-1,384) |
| of those, shed by the in-flight cap (never sent) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| server requests received | 12,200 (12,046-12,325) | 8,410 (8,370-8,438) | 9,122 (9,109-9,138) | 9,200 (9,164-9,259) | 8,782 (8,764-8,816) | 9,560 (9,530-9,589) | 8,860 (8,812-8,917) | 8,769 (8,740-8,819) | 8,416 (8,398-8,447) |
| retry amplification (server req / logical call sent) | 1.32 | 1.09 (1.09-1.10) | 1.14 (1.13-1.14) | 1.15 (1.14-1.15) | 1.01 (0.99-1.01) | 1.10 | 1.00 | 1.02 (1.01-1.03) | 0.93 |
| server requests during outage window | 4,924 (4,835-5,012) | 1,249 (1,221-1,276) | 1,898 (1,838-1,948) | 1,992 (1,932-2,024) | 1,610 (1,573-1,629) | 2,259 (2,252-2,274) | 1,695 (1,667-1,749) | 1,649 (1,620-1,668) | 1,287 (1,277-1,297) |
| peak server req/s during outage (250 ms buckets) | 1,099 (1,096-1,100) | 459 (448-468) | 599 (572-616) | 612 (596-640) | 604 (592-616) | 585 (572-604) | 535 (508-564) | 596 (564-616) | 580 (564-596) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 2 |
| latency p95, all calls (ms) | 40 (36-44) | 24 (10-34) | 48 (38-53) | 57 (48-62) | 17 (12-24) | 27 (26-29) | 10 (10-12) | 23 (18-26) | 7 (6-10) |
| calls started during outage | 1,975 (1,941-2,011) | 561 (550-574) | 824 (806-835) | 859 (837-871) | 1,474 (1,431-1,536) | 1,376 (1,371-1,385) | 1,595 (1,556-1,640) | 1,385 (1,365-1,410) | 1,780 (1,767-1,791) |
| of those, failed | 0 | 11 (9-12) | 30 (26-32) | 33 (30-36) | 805 (752-884) | 486 (481-491) | 900 (868-932) | 696 (669-735) | 1,240 (1,224-1,253) |
| latency p95, calls started during outage (ms) | 84 (79-89) | 2,607 (1,603-3,109) | 1,217 (1,178-1,285) | 1,066 (1,010-1,114) | 480 (442-518) | 440 (417-460) | 379 (369-388) | 551 (533-564) | 239 (222-253) |
| latency max, calls started during outage (ms) | 245 (208-270) | 3,117 (3,117-3,118) | 2,759 (2,490-2,948) | 1,994 (1,984-2,000) | 1,304 (1,228-1,365) | 1,911 (1,814-1,972) | 1,312 (1,296-1,336) | 1,339 (1,254-1,392) | 1,308 (1,167-1,392) |
| first success after outage end (ms) | 4 (2-5) | 2 (1-2) | 6 (2-10) | 5 (2-7) | 7 (4-10) | 2 (1-3) | 4 (1-10) | 5 (0-11) | 3 (0-6) |
| recovery time to 90% of baseline success rate (ms) | 0 | 750 (500-1,000) | 500 (250-750) | 500 | 750 | 0 | 750 | 750 | 750 |

## Configs

- **naive**: fixed 10 ms delay, no jitter, up to 20 attempts, no deadline
- **backoff-no-jitter**: exponential 0.1 s x2 (cap 5 s), no jitter, 6 attempts, no deadline
- **backoff-full-jitter**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, no deadline
- **resilient**: exponential 0.1 s x2 (cap 5 s), full jitter, 6 attempts, 2 s deadline, 15 req/s token bucket (burst 5) per client
- **resilient+breaker**: resilient + circuit breaker per client (opens after 5 failures, 1 s cool-off)
- **resilient+budget**: resilient + retry budget per client (20% of calls + 3, 10 s window)
- **resilient+breaker+budget**: resilient + the breaker and the retry budget above, together
- **resilient+breaker+0.25s-timeout**: resilient + breaker, with a 0.25 s per-attempt timeout instead of 2 s, so a slow failure is counted after 0.25 s
- **resilient+rate-breaker**: resilient + breaker that also opens when half of the last 2 s of calls failed (at least 10 calls)

## Caveats

- Client and server run on the same machine, so they compete for CPU and there is no network latency or variance. Absolute numbers are not production numbers.
- The server is a single uvicorn process answering 503 from middleware during the outage; a failing real service is usually slower and more expensive per request.
- Recovery time is measured on client-side completions bucketed at 250 ms.
