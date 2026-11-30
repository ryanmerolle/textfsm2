# Performance

Goals (AGENTS.md): faster parsing for ETL workloads, less CPU time and
memory per parse, and free-threaded at least as fast as standard Python;
never at the cost of exactness.

## Measure on release builds only

- The editable build from `make sync` uses a fast-compile profile: never
  benchmark it.
- `scripts/bench/compare.sh` (hyperfine, wall time and peak memory) and
  `make gate ARGS='--base main'` (the pass/fail benchmark gate) build release
  wheels themselves. CI posts the same comparison on every PR.
- Record runs worth keeping with `make gate ARGS='--record'`; compare only
  results from the same machine.
- A build flag (in `.cargo/config.toml`, never ad-hoc `RUSTFLAGS`) or a
  lowered gate floor needs its measurement written next to it.

## Where time goes

- **Engine choice**: `regex-automata` (`Slim`) is fastest, `fancy-regex`
  slower, CPython `re` (`Engine::Python`) slowest and needs the
  interpreter. Widening safe translation in `pyre.rs` moves patterns to
  faster engines, only when proven exact (`exactness.md`).
- **Per-line work** in `engine.rs`'s run loop dominates large outputs:
  avoid allocating per line or per rule; reuse buffers (the scratch pool,
  `Vec::clear()` instead of a new `Vec`).
- **The Python boundary**: converting rows to Python objects costs real
  time; interned strings and building lists once help.
- **Template compilation** is cached process-wide; changes that make cache
  keys differ (or the cache miss path slower) hurt `clitable` and
  ntc-templates workloads most.

## Idioms that usually help

- Borrow (`&str`, `&[T]`) instead of cloning; return owned values once.
- `Vec::with_capacity` when the size is known.
- Iterators over index loops (bounds checks disappear, and no panics).
- `Box` large, rarely used variants so common ones stay small (see the
  boxed engines in `engine.rs`).
- Keep the hot path free of locks; take a `Mutex` once per call, not per
  line.

## Reviewing a performance change

- Is there a release-build measurement, and is it on the workload that
  matters (`ntc_cold`, `ntc_warm`, `ntc_threads`)?
- Does free-threaded still keep up with standard (`make gate`)?
- Is peak memory still reasonable (the impact comment reports it)?
- Was exactness proven again (`make reference`, `make differential`)?
