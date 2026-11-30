# Benchmarks

<!-- bench-table:start -->
Apple M1 Pro (macOS arm64), CPython 3.15.2, release build (`maturin build
--release`), vs `textfsm` 2.1.1 from PyPI. ntc-templates workloads use
ntc-templates 9.4.0 (06fa3338, 2026-11-19).

![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](../assets/benchmark-ntc-light.svg#only-light)
![ntc-templates 9.4.0 (06fa3338) parse_output (1,906 files): textfsm2 vs textfsm](../assets/benchmark-ntc-dark.svg#only-dark)

| Workload | textfsm 2.1.1 | textfsm2 | Speedup | Time saved |
|---|---:|---:|---:|---:|
| cisco_ios `show interfaces`: construct + ParseText | 1.65 ms | 0.23 ms | 7.2× | 86.1% |
| brocade `show interfaces` (3.2k lines): ParseText | 34.3 ms | 3.46 ms | 9.9× | 89.9% |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 17.0 ms | 1.74 ms | 9.7× | 89.7% |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 17.1 ms | 1.81 ms | 9.5× | 89.4% |
| 32 × nxos bgp parses on 4 threads | 563.2 ms | 18.4 ms | 30.7× | 96.7% |
| ntc-templates `parse_output` (1,906 files, cold cache) | 6.61 s | 812.4 ms | 8.1× | 87.7% |
| ntc-templates `parse_output` (1,906 files, warm cache) | 6.56 s | 403.4 ms | 16.3× | 93.8% |
| **Overall (geometric mean across 7 workloads)** | — | — | **11.5×** | **91.3%** |

A short-lived process that compiles one template, parses one output, and exits
takes 61.0 ms against textfsm's 55.6 ms (peak RSS 27.7 MB vs 24.7 MB)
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
| Parsing workloads 1–5 (one process) | 36 MB | 35 MB | -4% | 56 MB |
| ntc-templates `parse_output` (1,906 files, cold cache) | 52 MB | 98 MB | +89% | 112 MB |
| ntc-templates `parse_output` (1,906 files, warm cache) | 50 MB | 260 MB | +421% | 273 MB |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 52 MB | 269 MB | +413% | 307 MB |

| CPU time | textfsm 2.1.1 | textfsm2 3.15 | Change | textfsm2 3.15t |
|---|---:|---:|---:|---:|
| cisco_ios `show interfaces`: construct + ParseText | 1.65 ms | 0.23 ms | -86% | 0.23 ms |
| brocade `show interfaces` (3.2k lines): ParseText | 34.3 ms | 3.46 ms | -90% | 3.43 ms |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 17.0 ms | 1.74 ms | -90% | 1.76 ms |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 17.1 ms | 1.81 ms | -89% | 1.78 ms |
| 32 × nxos bgp parses on 4 threads | 564.5 ms | 68.9 ms | -88% | 67.4 ms |
| ntc-templates `parse_output` (1,906 files, cold cache) | 6.55 s | 807.5 ms | -88% | 792.7 ms |
| ntc-templates `parse_output` (1,906 files, warm cache) | 6.55 s | 399.7 ms | -94% | 427.8 ms |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 6.90 s | 540.0 ms | -92% | 521.1 ms |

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
| cisco_ios `show interfaces`: construct + ParseText | 0.23 ms | 0.23 ms | 0.99× ✓ |
| brocade `show interfaces` (3.2k lines): ParseText | 3.46 ms | 3.43 ms | 1.01× ✓ |
| nxos `show ip bgp neighbors` (3.5k lines): ParseText | 1.74 ms | 1.76 ms | 0.99× ✓ |
| nxos `show ip bgp neighbors` (3.5k lines): ParseTextToDicts | 1.81 ms | 1.78 ms | 1.02× ✓ |
| 32 × nxos bgp parses on 4 threads | 18.4 ms | 17.7 ms | 1.04× ✓ |
| ntc-templates `parse_output` (1,906 files, cold cache) | 812.4 ms | 793.3 ms | 1.02× ✓ |
| ntc-templates `parse_output` (1,906 files, warm cache) | 403.4 ms | 436.4 ms | 0.92× ✗ |
| ntc-templates `parse_output` (1,906 files, warm cache, 4 threads) | 374.7 ms | 179.6 ms | 2.09× ✓ |

Goal met on 7 of 8 workloads; slower on: ntc-templates `parse_output` (1,906
files, warm cache).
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
