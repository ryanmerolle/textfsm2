# How it works

`textfsm2` replaces TextFSM's template compiler and line-matching loop with
compiled Rust while delegating back to Python whenever behaviour depends on
user-supplied Python code.

![Python calls on the left, the Rust core on the right, and the Python fallback below](../assets/how-it-works-light.svg#only-light)
![Python calls on the left, the Rust core on the right, and the Python fallback below](../assets/how-it-works-dark.svg#only-dark)

- **`TextFSM(template)`** passes the template's lines to `compile_template`, a
  port of `_Parse` and `_ValidateFSM` that raises the same errors with the same
  line numbers. CPython's `re` decides whether a regex is valid, and compiled
  templates are cached.
- **`fsm.ParseText(text)`** calls `Machine.run`, a port of `ParseText`,
  `_CheckLine`, `_AppendRecord` and the option hooks that runs with the GIL
  released.
- **`fsm.values`, `fsm.states` and the other attributes** are built from the
  compiled program on first access, and the runtime state is synced both ways.

## Exactness first

The complete pure-Python reference implementation remains in `parser.py`.
`TextFSM` automatically falls back to Python whenever behaviour depends on
Python code: a custom `options_class`, a subclass or instance overriding FSM
hooks (`_CheckLine`, `_CheckRule`, `_AppendRecord`, etc.), `bytes` templates, or
direct calls to internal methods. Everything else runs in Rust with the GIL
released.

## Regex engines

`textfsm2` translates Python `re` syntax into Rust regex engines while
preserving Python group numbering and literal quirks (`{`, `\<`, `{,n}`, `[`
inside classes, octal escapes). Each translated pattern is cross-checked against
CPython's `groups` and `groupindex` and routed to one of three engines:

1. Finite automata (`regex-automata`) for almost every pattern (15,093 of 15,162
   patterns in `ntc-templates`).
2. `fancy-regex` for lookaround and backreferences.
3. CPython's own `re` for constructs Rust automata cannot reproduce identically,
   such as possessive quantifiers, atomic groups, and repeated sub-expressions
   that can match the empty string when their captures are needed.

Each rule also extracts lightweight prefilter guards (leading whitespace,
anchored ASCII prefix, or required literal substring) so non-matching rules skip
full regex evaluation cleanly.

## Unicode and line handling

ASCII inputs—nearly all router CLI output—run through compact byte-level
automata implementing Python's semantics for `\w`, `\d`, `\s`, and `\b`. On
non-ASCII lines, patterns whose semantics depend on Unicode tables are evaluated
by CPython `re` (because CPython 3.15 and the Rust regex crates disagree on about
8,000 code points for `\w`), while all other patterns compile lazily to Unicode
automata.

## Memory and caching

Compiled `Program` instances live in a process-wide LRU cache (`TEXTFSM_CACHE_SIZE`,
default `128`), so repeated `CliTable` lookups or `TextFSM` constructions resolve
in a hash lookup without recompiling. Patterns compile lazily on first match,
and each cached program pools a warm search-buffer set (`TEXTFSM_SCRATCH_POOL`)
instead of allocating buffers per regex.
