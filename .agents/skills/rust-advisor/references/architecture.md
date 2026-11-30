# Architecture of the Rust core

textfsm2 is one Rust crate (`textfsm2-core`, built by maturin into the
extension module `textfsm2._core`) under a Python package that keeps
textfsm's API. Python owns the public API; Rust does the heavy work.

## Modules

| Module | Role |
|---|---|
| `src/lib.rs` | The PyO3 boundary: `compile_template`, the process-wide template cache, the `Program` and `Machine` classes, conversion of results to Python objects, diagnostics (`_translate`, `_rust_matches`) |
| `src/template.rs` | Template parsing and validation, a port of `TextFSM._Parse`: same error messages, line numbers and order of checks. Regex validity is delegated to CPython (`Validator`) |
| `src/engine.rs` | The compiled FSM and its runtime, a port of `ParseText` and the builtin option hooks. Chooses an engine per pattern (`Slim`, `Fancy`, `Python`) |
| `src/pyre.rs` | Translation of Python `re` syntax into `regex` / `fancy-regex` syntax, with flags that force a CPython fallback |
| `src/text.rs` | Python `str` semantics (`rstrip`, `splitlines`, `\s`, `\w`) reproduced character for character |

`python/textfsm2/parser.py` wraps the core and keeps the original Python code
paths. They run when the Rust core must not: custom `options_class`,
overridden hooks such as `_AppendRecord`, `bytes` templates, and patterns
that need CPython `re` (`docs/explanation/how-it-works.md`).

## Data flow

1. `TextFSM(template)` calls `_core.compile_template(lines, max_name_len)`.
   The process-wide cache (`CACHE`, a `Mutex`, LRU with a byte budget) is
   keyed on the template text, so building `TextFSM` objects repeatedly (as
   `clitable` does on every call) is cheap.
2. A cache miss parses the template (`template.rs`), validating each regex
   with CPython, then builds an `engine::Program` with the GIL released.
   `Program` is a `frozen` pyclass around `Arc<engine::Program>`: immutable,
   shared by every `TextFSM` using that template, on any thread.
3. `ParseText` runs a `Machine` (one per `TextFSM` instance, holding the
   mutable run state) with the GIL released (`py.detach`); only `Python`
   engine patterns re-attach to call CPython `re`.
4. Rows come back as Rust values and are converted to Python lists and
   strings (`ToPy`), with interned names reused.

## Where a change belongs

- Behaviour visible to users (results, errors) must change in **both** the
  Rust path and the Python path in `parser.py`, or the two disagree depending
  on which path a template takes. `tests/test_consistency.py` compares them.
- Anything that depends on CPython internals or user Python code stays in
  Python.
- New native work should run without the GIL and touch Python objects only
  at the boundary in `lib.rs`.
- Keep `python/textfsm2/_core.pyi` in sync with `lib.rs`
  (`tests/test_stubs.py`).

## Dependencies

`pyo3` (abi3 from Python 3.11, plus version-specific free-threaded builds),
`regex` and `regex-automata` (the fast engines), `fancy-regex` (lookaround,
backreferences). `deny.toml` forbids duplicate versions and unknown sources;
add a crate only when it earns its place, and check its license is allowed.
