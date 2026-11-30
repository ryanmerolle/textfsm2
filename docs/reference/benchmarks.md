# Benchmarks

<!-- bench-table:start -->
Apple M1 Pro (macOS arm64), CPython 3.15.2, release build (`maturin build
--release`), vs `textfsm` 2.1.1 from PyPI. ntc-templates workloads use
ntc-templates 9.4.0 (06fa3338, 2026-11-19).

![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](../assets/benchmark-ntc-light.svg#only-light)
![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](../assets/benchmark-ntc-dark.svg#only-dark)

| Workload | textfsm 2.1.1 | textfsm2 | Speedup | Time saved |
|---|---:|---:|---:|---:|
| cisco_ios `show interfaces`: construct + ParseText | 1.66 ms | 0.23 ms | 7.1× | 85.9% |
| brocade `show interfaces` (3.2k lines): ParseText | 34.6 ms | 3.54 ms | 9.8× | 89.8% |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 17.0 ms | 1.79 ms | 9.5× | 89.5% |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 17.4 ms | 1.87 ms | 9.3× | 89.3% |
| 32 × nxos bgp parses on 4 threads | 561.2 ms | 18.6 ms | 30.2× | 96.7% |
| ntc-templates `parse_output` (1,906 files, cold cache) | 6.45 s | 769.2 ms | 8.4× | 88.1% |
| ntc-templates `parse_output` (1,906 files, warm cache) | 6.50 s | 399.6 ms | 16.3× | 93.9% |
| **Overall (geometric mean across 7 workloads)** | — | — | **11.4×** | **91.2%** |

A short-lived process that compiles one template, parses one output, and exits
takes 57.4 ms against textfsm's 58.6 ms (peak RSS 25.0 MB vs 23.1 MB)
(`scripts/bench/compare.sh -w oneshot`), because each regex is validated by
CPython and compiled in Rust.
<!-- bench-table:end -->

## Resource usage

Speed is half the goal: in ETL pipelines that parse device output at scale,
CPU time and memory decide how many workers fit on a host. These tables
compare both with textfsm, and with free-threaded Python.

<!-- bench-resources:start -->
Peak memory (RSS) of each benchmark process, from interpreter start to exit, and
CPU time (all threads, user + system) per run. Same machine and builds as above;
ntc-templates 9.4.0 (06fa3338, 2026-11-19). Lower is better.

| Peak memory | textfsm 2.1.1 | textfsm2 3.15 | Change | textfsm2 3.15t |
|---|---:|---:|---:|---:|
| Parsing workloads 1–5 (one process) | 38 MB | 35 MB | -7% | 47 MB |
| ntc-templates `parse_output` (1,906 files, cold cache) | 51 MB | 98 MB | +90% | 106 MB |
| ntc-templates `parse_output` (1,906 files, warm cache) | 49 MB | 258 MB | +425% | 267 MB |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 52 MB | 266 MB | +406% | 300 MB |

| CPU time | textfsm 2.1.1 | textfsm2 3.15 | Change | textfsm2 3.15t |
|---|---:|---:|---:|---:|
| cisco_ios `show interfaces`: construct + ParseText | 1.66 ms | 0.23 ms | -86% | 0.23 ms |
| brocade `show interfaces` (3.2k lines): ParseText | 34.6 ms | 3.54 ms | -90% | 3.38 ms |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 17.0 ms | 1.79 ms | -89% | 1.72 ms |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 17.4 ms | 1.87 ms | -89% | 1.79 ms |
| 32 × nxos bgp parses on 4 threads | 562.1 ms | 70.0 ms | -88% | 72.8 ms |
| ntc-templates `parse_output` (1,906 files, cold cache) | 6.45 s | 769.2 ms | -88% | 791.2 ms |
| ntc-templates `parse_output` (1,906 files, warm cache) | 6.50 s | 399.5 ms | -94% | 422.6 ms |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 6.95 s | 530.5 ms | -92% | 502.9 ms |

The warm-cache rows keep up to 2,048 compiled templates in memory
(`TEXTFSM_CACHE_SIZE=2048`); that cache is where most of the extra memory goes.
See the notes below for trading memory against speed.
<!-- bench-resources:end -->

## Free-threaded Python

textfsm2 supports free-threaded CPython: the extension never re-enables
the GIL, and threads give the same results as a sequential run. On a
free-threaded build, the Python half of each parse (ntc-templates, `CliTable`,
the record handling in `parser.py`) runs in parallel too, so multi-threaded
parsing scales with cores instead of queueing on the GIL.

<!-- bench-ft:start -->
textfsm2 on free-threaded CPython 3.15.2 (3.15t) against standard CPython
3.15.2: same machine, same sources, release builds, ntc-templates 9.4.0
(06fa3338, 2026-11-19). Goal: as fast as or faster on every workload (✓ within
5%; above 1× is faster).

| Workload | Standard 3.15 | Free-threaded 3.15t | 3.15t vs 3.15 |
|---|---:|---:|---:|
| cisco_ios `show interfaces`: construct + ParseText | 0.23 ms | 0.23 ms | 1.02× ✓ |
| brocade `show interfaces` (3.2k lines): ParseText | 3.54 ms | 3.38 ms | 1.05× ✓ |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 1.79 ms | 1.72 ms | 1.04× ✓ |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 1.87 ms | 1.79 ms | 1.04× ✓ |
| 32 × nxos bgp parses on 4 threads | 18.6 ms | 19.0 ms | 0.98× ✓ |
| ntc-templates `parse_output` (1,906 files, cold cache) | 769.2 ms | 791.3 ms | 0.97× ✓ |
| ntc-templates `parse_output` (1,906 files, warm cache) | 399.6 ms | 422.7 ms | 0.95× ✗ |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 365.2 ms | 166.8 ms | 2.19× ✓ |
<!-- bench-ft:end -->

## Notes

- **Catastrophic backtracking:** One template in `ntc-templates`
  (`cisco_s300_show_vlan`) contains `^(\s*-*)*\s*$`, which makes CPython's `re`
  backtrack exponentially (`textfsm` needs 2.3 s for a 15-line input).
  `textfsm2` evaluates that rule with a linear-time automaton and produces
  the identical result, because the rule extracts no values.
- **Cold vs. warm cache:** `ntc-templates` cycles through roughly 1,000
  distinct templates—more than the default `TEXTFSM_CACHE_SIZE=128` holds—so a
  cold run recompiles templates on every miss, while a warm run
  (`TEXTFSM_CACHE_SIZE=2048`) hits cached programs and pooled search caches.
- **Memory:** A compiled template costs about 100 KB, plus about 130 KB of warm
  search caches once used. The default cache of 128 templates stays under about
  30 MB. With `TEXTFSM_CACHE_SIZE=0`, memory use matches upstream `textfsm` and
  parsing stays about 3× faster.

## Reproducing locally

The published numbers are refreshed for every release by `make release`, on
the machine named above. Pull requests get a separate comment comparing
ntc-templates performance and coverage with their base branch.

Every benchmark builds a real `--release` wheel (`maturin build --release`) into
an isolated environment under `.bench/` (never the editable dev build):

```sh
uv run --no-sync python scripts/bench/update_docs.py
scripts/bench/compare.sh
```
