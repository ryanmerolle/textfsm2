# Errors and panics

## The rule: no panics in production code

A Rust panic inside the extension reaches Python as
`pyo3_runtime.PanicException`. That is never a textfsm exception, so any
panic reachable from user input is an exactness bug, and in a parser fed
device output it is also a robustness bug.

- `unwrap()` and `expect()` are linted (`unwrap_used`, `expect_used`);
  `clippy.toml` allows them in tests.

- Prefer code that cannot fail: `if let`, `let ... else`, `match`,
  `get_or_init`, `Option::insert`, iterators over indexing.

- Where an invariant established elsewhere guarantees a value, keep
  `expect` and say so:

  ```rust
  #[expect(
      clippy::expect_used,
      reason = "template.rs rejects templates without a Start state"
  )]
  let start = def.state_index("Start").expect("validated");
  ```

  The `reason` names the invariant and where it is enforced. `#[expect]`
  (not `#[allow]`) fails the build if the lint ever stops firing, so stale
  suppressions do not pile up.

- Indexing (`v[i]`) and arithmetic can panic too: prefer `get`, iterators,
  and checked or saturating arithmetic where the bound is not obvious.

- A poisoned `Mutex` (a thread panicked while holding it) is recovered with
  `.unwrap_or_else(PoisonError::into_inner)` rather than propagating the
  panic, as the template cache does.

## Errors that reach Python

- Functions exported with `#[pyfunction]` / `#[pymethods]` return
  `PyResult<T>`; `?` propagates a `PyErr` (Python's exception) up to the
  caller. Think of `PyResult` as "this may raise".
- textfsm's exception types (`TextFSMTemplateError`, `TextFSMError`) are
  raised with exactly the message textfsm would produce; the core raises its
  own `TemplateError` / `FSMError` and `parser.py` maps them. Keep messages
  identical to upstream, including line numbers.
- Internal errors that are not user-facing (`Unsupported` in `pyre.rs`) are
  plain Rust types that select a fallback; they never reach the user.
- Do not invent new exception types or messages for behaviour textfsm
  already defines.

## Reviewing error handling

- Can this input from a template or device output reach a panic?
- Is the error raised the same type, with the same message, as textfsm's?
- Does a fallible step leave state half-updated (rows published, cache
  entries inserted) in a way textfsm would not?
