# Changelog

User-visible changes go under `## Unreleased`. `make release` turns that
section into the next version and adds its measured impact on coverage and
ntc-templates performance.

## Unreleased

Parity with textfsm 2.1.2, the latest release, and the fixes on textfsm's
main branch since then:

- **Behaviour change:** textfsm2 now follows textfsm 2.1.2 for
  non-participating alternation groups (google/textfsm#151): a `Value` whose
  group did not take part in a match keeps its value instead of becoming
  `None` (a literal `None` in a `List`, a cleared `Filldown`). This changes
  the results of 28 ntc-templates 9.4.1 tests, whose reference data expects
  textfsm 2.1.1. Set `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0`, or
  `TextFSM.SKIP_NONPARTICIPATING_GROUPS = False`, to keep 2.1.1's results.
- A `Value` regex may end in an escaped backslash, such as
  `Value beer (boo\\)`; only an odd number of backslashes before the closing
  parenthesis escapes it (google/textfsm#154, textfsm 2.1.2).
- `TextTable.sort()` sorts columns that mix numbers with text, numbers
  first, and columns holding `List` values, instead of raising `TypeError`
  (google/textfsm#158, textfsm 2.1.2).
- `CliTable.ParseCmd()` accepts `templates` as a list of names as well as a
  `:`-separated string (google/textfsm#164).
- `TextTable.extend()`, which `CliTable.ParseCmd()` uses to merge the tables
  of several templates, looks rows up by key instead of scanning the other
  table for every row (google/textfsm#161).
- The pager shows empty text instead of raising `ZeroDivisionError`
  (google/textfsm#162), reads keys as `str` on Windows (google/textfsm#163),
  and no longer closes `sys.stdin` when no `/dev/tty` is available
  (google/textfsm#180).

## 0.1.1 - 2026-12-02

- `TextTable.NewRow` and `TextTable.Append` now follow in-place changes to the
  header row's `.header`/`.values` lists, as textfsm does; 0.1.0 could keep
  the old column names, or accept a row of the old width, after such a change.
- Reading a parser's `values`, `states`, `state_list`, `value_map` or
  `_cur_state` from several threads at once is now safe: every thread gets the
  same objects. In 0.1.0 a thread could raise `AttributeError` or `KeyError`
  while another was building them, or build its own copy.
- Smaller wheels: release builds strip symbols and compile only the
  `regex-automata` features textfsm2 uses.

### Impact

Compared with v0.1.0, measured with release builds in the benchmark gate run
recorded in `scripts/bench/results/`. The README and docs numbers come from a
separate `scripts/bench/update_docs.py` run, so they can differ slightly.

#### Coverage

| Lines covered | 0.1.0 | 0.1.1 | Change |
|---|---:|---:|---:|
| Python (`textfsm2`) | 86.4% | 87.7% | +1.3 pp |
| Rust (`_core`) | 89.0% | 89.0% | ±0.0 pp |

#### Performance

Release builds parsing all 1,906 test files of ntc-templates 9.4.0 (06fa3338,
2026-11-19) on Python 3.15.2.

| ntc-templates `parse_output` | 0.1.0 | 0.1.1 | Change | vs `textfsm==2.1.1` |
|---|---:|---:|---:|---:|
| cold cache | 737 ms | 689 ms | -6.5% (faster) | 9.3× faster |
| warm cache | 389 ms | 346 ms | -10.9% (faster) | 18.9× faster |
| warm cache, 4 threads | 357 ms | 316 ms | -11.6% (faster) | 21.0× faster |

#### Free-threaded Python

The same builds on free-threaded Python 3.15.2. Goal: as fast as or faster than
standard 3.15 on every workload (✓ within 5%; above 1× is faster).

| ntc-templates `parse_output` | 0.1.0 | 0.1.1 | Change | vs standard 3.15 |
|---|---:|---:|---:|---:|
| cold cache | 754 ms | 722 ms | -4.3% (noise) | 0.95× ✓ |
| warm cache | 409 ms | 378 ms | -7.6% (faster) | 0.92× ✗ |
| warm cache, 4 threads | 163 ms | 150 ms | -7.8% (faster) | 2.10× ✓ |

#### Resource usage

Peak memory (RSS) of each workload process and CPU time (all threads, user +
system) per run, on the same builds. Below 1× uses less.

| Peak memory | 0.1.0 | 0.1.1 | Change | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|---:|---:|
| cold cache | 95 MB | 94 MB | -1.1% (noise) | 1.84× textfsm | 1.10× 3.15 |
| warm cache | 259 MB | 258 MB | -0.1% (noise) | 5.22× textfsm | 1.03× 3.15 |
| warm cache, 4 threads | 266 MB | 268 MB | +0.6% (noise) | 5.15× textfsm | 1.12× 3.15 |

| CPU time | 0.1.0 | 0.1.1 | Change | vs textfsm | 3.15t vs 3.15 |
|---|---:|---:|---:|---:|---:|
| cold cache | 737 ms | 689 ms | -6.5% (faster) | 0.11× textfsm | 1.05× 3.15 |
| warm cache | 389 ms | 346 ms | -10.9% (faster) | 0.05× textfsm | 1.09× 3.15 |
| warm cache, 4 threads | 513 ms | 474 ms | -7.6% (faster) | 0.07× textfsm | 0.98× 3.15 |

Best of 5 interleaved rounds on Darwin arm64. Changes under ±5% are usually
noise.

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
