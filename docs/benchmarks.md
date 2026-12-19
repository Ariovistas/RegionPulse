# Benchmarks

These numbers come from this lab on one machine. They say how the local implementation behaves, not how
the AWS design would perform. Re-run them yourself; the commands are seeded and the raw JSON is committed
next to the charts.

## Read latency

```bash
regionpulse bench --days 30 --rates 10,25,50 --seconds 5 --out demo-output/bench
```

The bench loads 30 days of seeded history for two services seen from two regions into one regional SQLite
store (172,800 observations plus heartbeats, 259,200 rows), serves that region's public API on a loopback port
and sends an open-loop mix of `/v1/status` and history requests at each target rate. Raw result: [charts/bench.json](charts/bench.json).

| Target rate | Requests | Errors | p50 | p95 | p99 |
|---|---|---|---|---|---|
| 10 req/s | 50 | 0 | 2.15 ms | 2.80 ms | 4.70 ms |
| 25 req/s | 125 | 0 | 2.13 ms | 2.63 ms | 2.99 ms |
| 50 req/s | 250 | 0 | 2.11 ms | 2.81 ms | 3.50 ms |

![Read latency chart](charts/bench.svg)

Loading the fixture took about 8 seconds. With 5-second levels the p99 rests on a handful of requests, so
treat it as a rough figure; raise `--seconds` for steadier tails.

## Failover trials

```bash
regionpulse trials --count 200 --seed 7 --out demo-output/trials
```

Each trial picks a scenario, a target region and a duration from the seed, runs the simulated lab, and
measures recovery with the independent observer at the faulted region, the other region and the shared
hostname. Raw result for 200 trials: [charts/trials-200.json](charts/trials-200.json).

| Scenario | Measured at | Samples | Median upper bound | Max upper bound | Outcomes |
|---|---|---|---|---|---|
| single-api | shared hostname | 131 | 28 s | 30 s | 67 recovered, 64 no observed outage |
| single-api | faulted region | 131 | 144 s | 243 s | 131 recovered |
| replication-pause | direct (both regions) | 34 | 187 s | 244 s | 26 recovered, 8 no observed outage |
| replication-pause | shared hostname | 34 | 184 s | 244 s | 13 recovered, 21 no observed outage |
| writer-halt | direct (both regions) | 70 | 242 s | 302 s | 40 recovered, 30 no observed outage |
| writer-halt | shared hostname | 35 | 242.5 s | 301 s | 20 recovered, 15 no observed outage |

How to read it:

- **single-api:** visitors on the shared hostname see at most about 30 s of trouble, which is the router's
  failure threshold times its check interval plus the cached answer's TTL. The faulted region itself is back
  only when the fault expires.
- **replication-pause and writer-halt** are freshness problems. They last as long as the fault, because no
  routing change fixes missing data. "No observed outage" means the data never went stale before the fault
  ended, which happens for short faults.

![Trial chart](charts/trials.svg)
