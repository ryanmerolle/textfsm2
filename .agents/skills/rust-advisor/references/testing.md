# Testing a Rust change

Rust unit tests check the pieces; the Python suites prove the behaviour.

## Rust

- Unit tests live in `#[cfg(test)] mod tests` at the bottom of each module
  (`cargo test --lib`). They suit pure logic: `pyre.rs` translation cases,
  `text.rs` string semantics, cache bookkeeping.
- The dev profile uses `opt-level = 1` so regex compilation in tests stays
  quick.
- Tests may use `unwrap()`/`expect()` (`clippy.toml`).
- `cargo lint` runs the same clippy as CI (pedantic, warnings denied).
- `cargo +1.88 check --lib` (the `rust-version` in Cargo.toml) catches APIs
  newer than the minimum; CI's `msrv` job runs it.

## Python (after `make sync`, which rebuilds the extension)

| Command | Proves |
|---|---|
| `uv run --no-sync pytest -m ''` | The project tests, slow cases included |
| `tests/test_regex_fuzz.py` (`make fuzz`) | Translated patterns match CPython `re` |
| `tests/test_consistency.py -m ''` | Rust and Python paths agree on every ntc template |
| `tests/test_stubs.py` | `_core.pyi` matches `lib.rs` |
| `tests/test_free_threading.py`, `make test-ft` | Threads give sequential results; GIL stays off |
| `make reference` | textfsm's own suite and ntc-templates' suite |
| `make differential` | Outputs, exceptions and FSM state equal textfsm's |
| `make upstream` | Every recorded upstream difference behaves as declared |

## What to add with a change

- A regex syntax change: unit tests in `pyre.rs`, and run the fuzz test
  with more seeds (`make fuzz SEEDS=2000`).
- A runtime change in `engine.rs`: a case in `tests/test_api.py` or
  `test_consistency.py` that exercises the path, and the differential test.
- New shared state: a case in `tests/test_free_threading.py`.
- A new exported function or class: update `_core.pyi`.
- A Python-version-specific behaviour: a test that compares against the
  running CPython (as `test_nonword_boundary_matches_cpython` does).
