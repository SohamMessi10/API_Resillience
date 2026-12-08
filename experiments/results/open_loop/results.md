# Outage experiment results

- Command: `python -m experiments.outage --repeats 3 --workload open --rate 7 --out experiments/results/open_loop`
- Date (UTC): 2026-12-08 05:42
- Machine: Linux-6.18.44-fc-v1362-x86_64-with-glibc2.39, Intel(R) Xeon(R) Processor @ 2.30GHz, 4 logical CPUs, Python 3.12.3
- Clients C=50, duration T=20.0 s, outage 5.0-10.0 s, seed 0, repeats 3
- Outage mode: fast (503 at once)
- Workload: open loop: each client issues GET /ok as a Poisson process at 7 calls/s, at most 20 in flight (arrivals beyond that are shed).
- Values are the mean over repeats; (min-max) shown when repeats differ.

| metric | naive | backoff-no-jitter | backoff-full-jitter | resilient | resilient+breaker | resilient+budget | resilient+breaker+budget |
|---|---|---|---|---|---|---|---|
| logical calls | 7,089 (7,029-7,166) | 7,089 (7,029-7,166) | 7,088 (7,029-7,165) | 7,089 (7,029-7,166) | 7,089 (7,029-7,166) | 7,089 (7,029-7,166) | 7,089 (7,029-7,166) |
| successful calls | 6,194 (6,157-6,259) | 6,193 (6,125-6,268) | 6,199 (6,165-6,248) | 5,838 (5,803-5,898) | 5,117 (5,078-5,171) | 5,297 (5,259-5,362) | 5,115 (5,069-5,174) |
| failed calls | 894 (872-907) | 896 (844-946) | 889 (845-917) | 1,250 (1,226-1,268) | 1,972 (1,927-1,995) | 1,792 (1,760-1,812) | 1,973 (1,926-2,002) |
| of those, shed by the in-flight cap (never sent) | 892 (866-907) | 683 (570-797) | 618 (563-706) | 50 (46-54) | 0 | 0 | 0 |
| server requests received | 10,571 (10,382-10,743) | 10,645 (10,030-11,539) | 10,438 (9,989-10,999) | 9,666 (9,628-9,741) | 5,563 (5,535-5,615) | 7,923 (7,858-8,010) | 5,560 (5,530-5,612) |
| retry amplification (server req / logical call sent) | 1.71 (1.68-1.74) | 1.66 (1.57-1.77) | 1.61 (1.55-1.69) | 1.37 (1.37-1.38) | 0.78 (0.78-0.79) | 1.12 | 0.78 (0.78-0.79) |
| server requests during outage window | 4,374 (4,213-4,586) | 4,449 (3,764-5,402) | 4,234 (3,736-4,830) | 3,829 (3,816-3,845) | 447 (433-461) | 2,627 (2,588-2,649) | 446 (437-461) |
| peak server req/s during outage (250 ms buckets) | 1,317 (1,248-1,412) | 1,203 (960-1,456) | 1,195 (1,112-1,332) | 941 (880-1,040) | 659 (588-756) | 955 (880-1,044) | 633 (564-696) |
| latency p50, all calls (ms) | 2 | 2 | 2 | 2 | 1 | 2 | 1 |
| latency p95, all calls (ms) | 4,805 (4,736-4,880) | 4,540 (4,097-4,899) | 4,093 (3,803-4,419) | 2,001 (2,001-2,002) | 3 | 166 (128-208) | 3 |
| calls started during outage | 1,750 (1,708-1,772) | 1,763 (1,725-1,785) | 1,755 (1,721-1,774) | 1,794 (1,764-1,811) | 1,796 (1,764-1,817) | 1,795 (1,764-1,815) | 1,795 (1,764-1,816) |
| of those, failed | 751 (709-772) | 838 (786-904) | 794 (750-818) | 1,250 (1,226-1,268) | 1,796 (1,764-1,817) | 1,792 (1,760-1,812) | 1,795 (1,763-1,816) |
| latency p95, calls started during outage (ms) | 5,720 (5,614-5,794) | 5,364 (4,547-6,052) | 4,952 (4,692-5,269) | 2,009 (2,002-2,024) | 74 (56-107) | 620 (591-651) | 66 (49-93) |
| latency max, calls started during outage (ms) | 6,500 (6,410-6,577) | 6,186 (5,087-7,286) | 5,974 (5,470-6,529) | 2,086 (2,038-2,138) | 1,044 (1,008-1,083) | 1,961 (1,885-2,001) | 1,022 (1,007-1,040) |
| first success after outage end (ms) | 262 (217-306) | 205 (193-211) | 200 (172-240) | 8 (3-16) | 10 (3-24) | 3 | 10 (3-24) |
| recovery time to 90% of baseline success rate (ms) | 250 | 250 | 250 | 0 | 917 (750-1,000) | 0 | 917 (750-1,000) |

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
