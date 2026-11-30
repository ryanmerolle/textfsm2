# baseline on apple-m1-pro-darwin

2026-11-30, measured by `scripts/bench/gate.py`. Compare only with results from
the same machine. Load average 2.0 on 10 CPUs.

## Performance

Release builds parsing all 1,906 test files of ntc-templates 9.4.0 (06fa3338,
2026-11-19) on Python 3.15.2.

| ntc-templates `parse_output` | baseline | vs `textfsm==2.1.1` |
|---|---:|---:|
| cold cache | 733 ms | 8.8× faster |
| warm cache | 387 ms | 16.6× faster |
| warm cache, 4 threads | 356 ms | 18.9× faster |

## Free-threaded Python

The same builds on free-threaded Python 3.15.2. Goal: as fast as or faster than
standard 3.15 on every workload (✓ within 5%; above 1× is faster).

| ntc-templates `parse_output` | baseline | vs standard 3.15 |
|---|---:|---:|
| cold cache | 755 ms | 0.97× ✓ |
| warm cache | 409 ms | 0.95× ✗ |
| warm cache, 4 threads | 162 ms | 2.20× ✓ |

**Free-threading goal missed:** slower than standard on warm cache.

## Resource usage

Peak memory (RSS) of each workload process and CPU time (all threads, user +
system) per run, on the same builds. Below 1× uses less.

| Peak memory | baseline | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|
| cold cache | 95 MB | 1.88× textfsm | 1.11× 3.15 |
| warm cache | 258 MB | 5.28× textfsm | 1.03× 3.15 |
| warm cache, 4 threads | 265 MB | 5.13× textfsm | 1.13× 3.15 |

| CPU time | baseline | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|
| cold cache | 733 ms | 0.11× textfsm | 1.03× 3.15 |
| warm cache | 387 ms | 0.06× textfsm | 1.06× 3.15 |
| warm cache, 4 threads | 507 ms | 0.07× textfsm | 0.97× 3.15 |

Best of 5 interleaved rounds on Darwin arm64. Changes under ±5% are usually
noise.

## Benchmark gate: passed

Speed ratios, above 1× is faster. Floors guard against regressions;
`scripts/bench/gate.py` explains each one.

| Check | Workload | Ratio | Floor | Result |
|---|---|---:|---:|---|
| vs `textfsm==2.1.1` | cold cache | 8.80× | 4.00× | ✓ |
| 3.15t vs 3.15 | cold cache | 0.97× | 0.95× | ✓ |
| vs `textfsm==2.1.1` | warm cache | 16.57× | 8.00× | ✓ |
| 3.15t vs 3.15 (known shortfall, see FT_FLOORS) | warm cache | 0.95× | 0.85× | ✓ (below goal) |
| vs `textfsm==2.1.1` | warm cache, 4 threads | 18.91× | 8.00× | ✓ |
| 3.15t vs 3.15 | warm cache, 4 threads | 2.20× | 0.95× | ✓ |

Known shortfalls (goal 1.00×, not met yet): warm cache.
