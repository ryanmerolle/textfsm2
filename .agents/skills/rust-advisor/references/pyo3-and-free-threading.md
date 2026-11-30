# PyO3 and free-threaded Python

textfsm2 uses PyO3 0.30 and declares `#[pymodule(gil_used = false)]`: on
free-threaded Python (3.14t, 3.15t) nothing serialises calls into the core,
so the Rust side must be thread-safe on its own. Free-threaded must also be
at least as fast as standard Python (AGENTS.md).

## Types at the boundary

| Type | Meaning | Python analogy |
|---|---|---|
| `Python<'py>` | Proof that this thread is attached to the interpreter | being inside the interpreter |
| `Bound<'py, T>` | A Python object usable now, on this thread | a normal reference |
| `Py<T>` | A Python object you can store in a struct or move between threads | a stored reference |
| `PyResult<T>` | `Ok(value)` or `Err(PyErr)` | "returns or raises" |

Convert at the edges: take Python objects in `lib.rs`, turn them into Rust
values, do the work in Rust, convert results back.

## Releasing the interpreter

Long native work runs detached, so other threads (and other interpreters'
threads on free-threaded builds) can run:

```rust
let res = py.detach(|| prog.run(st, s, eof, skip_unmatched, &mut out));
```

Inside `detach`, no Python objects may be touched. Code that must call
CPython (`Engine::Python` patterns) re-attaches with `Python::attach`. Keep
attached sections short.

## Classes

- `#[pyclass(frozen)]` (like `Program`): immutable after creation, shareable
  between threads without locks. Prefer it for anything shared.
- A non-frozen class (like `Machine`) is mutable through `&mut self`; PyO3
  checks borrows at runtime, so two threads using the same instance at once
  get an error rather than a data race. One `Machine` belongs to one
  `TextFSM` object.

## Shared state

Anything reachable from more than one thread must be one of:

| Need | Use | Example |
|---|---|---|
| Immutable data | plain fields behind `Arc` | `Arc<engine::Program>` |
| Lazy initialisation | `OnceLock::get_or_init` | compiled engines, Python `re` patterns |
| A counter or flag | atomics (`AtomicBool`, `AtomicUsize`) | `NONWORD_BOUNDARY_MATCHES_EMPTY` |
| Mutable shared data | `Mutex` (short critical sections) | the template `CACHE`, the scratch pool |

Never use `RefCell`/`Cell` for shared state, and never hold a lock while
calling into Python (it can call back into the core, or block on another
thread that waits for the lock).

`OnceLock::get_or_init` is the right tool when two threads may race to
initialise: one value wins and both see it. Do not write
"if unset, compute and set, then read with `unwrap()`".

## Proving thread safety

- `tests/test_free_threading.py` parses from many threads and requires
  results identical to a sequential run; add a case when shared state
  changes.
- `make test-ft` runs the suite on 3.15t under gilguard, which fails if any
  import turns the GIL back on.
- Benchmarks compare 3.15t against 3.15 (`make gate`); a change that
  serialises threads shows up there.
