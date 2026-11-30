# Rust for a Python developer, through this codebase

Short explanations for questions that come up while working on `src/`.

## Ownership and borrowing

Every value has one owner; when the owner goes out of scope the value is
freed (no garbage collector). Instead of copying, code *borrows*:

- `&T` (shared borrow): read-only access, any number at once.
- `&mut T` (mutable borrow): read-write access, only one at a time, and no
  shared borrows meanwhile.

The borrow checker enforces this at compile time; it is what makes the core
safe to run on many threads without locks. When it rejects code, the usual
fix is to restructure (finish one borrow before starting another, or pass
data instead of holding references), not to `clone()` everything.

Python comparison: as if every object had exactly one variable owning it,
and functions received read-only or exclusive views of it.

## `Option` and `Result` instead of `None` and exceptions

- `Option<T>` is `Some(value)` or `None`; the compiler makes you handle
  `None`.
- `Result<T, E>` is `Ok(value)` or `Err(error)`; `?` returns the error to
  the caller, like letting an exception propagate.
- `unwrap()` means "crash if it is `None`/`Err`": in this project, only in
  tests (`errors-and-panics.md`).

## `match`, enums and `if let`

Rust enums carry data per variant (`Engine::Slim(..)`, `Engine::Python`);
`match` must cover every variant, so adding one makes the compiler list
every place to update. `if let Some(x) = value { ... }` handles one case.

## Traits

Like Python protocols or abstract base classes, checked at compile time:
`impl Iterator for SplitLines` makes it usable in `for` loops.

## Lifetimes (`'a`, `'py`)

Annotations that tell the compiler how long a borrowed value lives, so it
can prove references never outlive their data. `Bound<'py, T>` is tied to
the interpreter attachment `'py`; `Py<T>` is not, so it can be stored.

## Shared ownership and threads

| Rust | Python analogy |
|---|---|
| `Arc<T>` | a reference-counted object shared between threads |
| `Mutex<T>` | `threading.Lock` that also owns the data it protects |
| `OnceLock<T>` | a value computed once, thread-safely (like `functools.cache` on a property) |
| `AtomicBool` | a flag that threads can read and write without a lock |

## Reading compiler errors

- `cannot borrow ... as mutable because it is also borrowed as immutable`:
  two borrows overlap; end the first (finish using it) before the second.
- `... does not live long enough`: a reference outlives its data; return
  an owned value or keep the data alive longer.
- `the trait bound ... is not satisfied`: a type lacks a capability
  (`Send` for threads, `Clone`, `Display`); add the impl or change the
  type.
- `use of moved value`: ownership was handed to something else; borrow
  (`&value`) instead, or clone deliberately.

`rustc --explain E0502` (any error code) prints a full explanation.
