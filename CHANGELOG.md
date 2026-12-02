# Changelog

User-visible changes go under `## Unreleased`. `make release` turns that
section into the next version and adds its measured impact on coverage and
ntc-templates performance.

## Unreleased

- `TextTable.NewRow` and `TextTable.Append` now follow in-place changes to the
  header row's `.header`/`.values` lists, as textfsm does; 0.1.0 could keep
  the old column names, or accept a row of the old width, after such a change.

## 0.1.0 - 2026-11-30

Initial release of `textfsm2`:

- Drop-in replacement for `google/textfsm` (`import textfsm2 as textfsm`,
  plus `textfsm2.alias_textfsm()` for third-party libraries that import
  `textfsm`; compatible with `textfsm 2.1.1` by default, with opt-in support
  for `google/textfsm#151` via `SKIP_NONPARTICIPATING_GROUPS` or
  `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1`).
- Template compiler and FSM runtime rewritten in Rust (`textfsm2._core`),
  releasing the GIL during `ParseText` and caching compiled templates
  process-wide.
- Free-threaded Python support: `cp314t` and `cp315t` wheels, the GIL stays
  disabled (checked with gilguard in CI), and thread-safety tests that compare
  concurrent parsing with a sequential run.
- Exact fallback to CPython `re` and the Python implementation in `parser.py`
  for custom `options_class`, overridden hooks, non-ASCII Unicode-sensitive
  patterns, and regex constructs whose captures or matches cannot be modeled
  identically by Rust automata.

### Impact

Measured with release builds in the benchmark gate run recorded in
`scripts/bench/results/`. The README and docs numbers come from a separate
`scripts/bench/update_docs.py` run, so they can differ slightly.

#### Coverage

| Lines covered | 0.1.0 |
|---|---:|
| Python (`textfsm2`) | 86.4% |
| Rust (`_core`) | 46.2% |

#### Performance

Release builds parsing all 1,906 test files of ntc-templates 9.4.0 (06fa3338,
2026-11-19) on Python 3.15.2.

| ntc-templates `parse_output` | 0.1.0 | vs `textfsm==2.1.1` |
|---|---:|---:|
| cold cache | 763 ms | 8.5× faster |
| warm cache | 397 ms | 16.4× faster |
| warm cache, 4 threads | 364 ms | 18.7× faster |

#### Free-threaded Python

The same builds on free-threaded Python 3.15.2. Goal: as fast as or faster than
standard 3.15 on every workload (✓ within 5%; above 1× is faster).

| ntc-templates `parse_output` | 0.1.0 | vs standard 3.15 |
|---|---:|---:|
| cold cache | 784 ms | 0.97× ✓ |
| warm cache | 418 ms | 0.95× ✗ |
| warm cache, 4 threads | 166 ms | 2.19× ✓ |

#### Resource usage

Peak memory (RSS) of each workload process and CPU time (all threads, user +
system) per run, on the same builds. Below 1× uses less.

| Peak memory | 0.1.0 | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|
| cold cache | 95 MB | 1.86× textfsm | 1.10× 3.15 |
| warm cache | 258 MB | 5.22× textfsm | 1.03× 3.15 |
| warm cache, 4 threads | 266 MB | 5.24× textfsm | 1.13× 3.15 |

| CPU time | 0.1.0 | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|
| cold cache | 763 ms | 0.12× textfsm | 1.03× 3.15 |
| warm cache | 397 ms | 0.06× textfsm | 1.05× 3.15 |
| warm cache, 4 threads | 530 ms | 0.08× textfsm | 0.95× 3.15 |

Best of 5 interleaved rounds on Darwin arm64. Changes under ±5% are usually
noise.
