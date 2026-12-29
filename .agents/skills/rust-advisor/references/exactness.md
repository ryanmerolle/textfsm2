# Exactness: matching textfsm and CPython `re`

textfsm2 exists to be faster without being different. Every review of the
Rust core asks first: can this change what a template returns or raises?

## The contract

- Results, exception types and exception messages match google/textfsm
  (main, which includes the 2.1.2 release; #151 can be switched back to
  2.1.1's behaviour with `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0`).
- Regex semantics match CPython `re` on the Python version running, including
  version-specific behaviour (for example, `\B` matches the empty string only
  from Python 3.14; `engine.rs` reads that at import).
- When in doubt, fall back. A pattern the Rust engines cannot reproduce
  faithfully must be evaluated by CPython; that is slower and always correct.

## How fallback works

`pyre::translate` returns a `Translation` with flags; `engine::compile`
chooses the engine from them:

| Flag | Meaning | Effect |
|---|---|---|
| `python_only` | Possessive quantifiers, atomic groups, captures referenced in an empty-matching loop: matching can differ | always `Engine::Python` |
| `empty_loop` | A quantified sub-pattern can match empty: spans and captures may differ | CPython when captures are needed |
| `unicode_sensitive` | `\w`, `\d`, word boundaries, case-insensitivity: Unicode tables may differ | CPython on non-ASCII input |
| `nonword_boundary` | Uses `\B` | CPython before Python 3.14 |
| `fancy` | Needs lookaround or backreferences | `fancy-regex` instead of `regex-automata` |

Group numbering is a safety net: if the translation's groups differ from
CPython's, the pattern falls back.

When adding syntax support, the rule is: translate only what is proven
identical; return `Err(Unsupported(...))` or set a flag for anything else.

## Python `str` semantics

Line splitting, stripping and character classes follow Python, not Rust
defaults: `text.rs` reproduces `str.splitlines()` (including `\x1c`-`\x1e`,
`\x85`, ` `), `str.rstrip()` and Python's `\s`. Never use Rust's
`lines()`, `trim_end()` or `char::is_whitespace()` where textfsm uses the
Python behaviour.

## Error messages

Messages are part of the contract, character for character, including
punctuation and line numbers (`"Invalid state name: '%s'. Line: %s"`).
Copy them from the upstream code, and grep for them in both `src/` and
`parser.py` when one changes.

## Proving it

A Rust change that can affect behaviour is proven with all of these, not
the project tests alone (AGENTS.md):

- `tests/test_regex_fuzz.py` (random patterns against CPython;
  `make fuzz SEEDS=2000` for more)
- `tests/test_consistency.py -m ''` (Rust and Python paths agree on every
  ntc-templates template)
- `make reference` (textfsm's suite and ntc-templates' 7,810 tests)
- `make differential` (outputs, exceptions and FSM state against textfsm,
  including mutated and fuzzed templates)
- `make upstream` when upstream behaviour is involved
