# Changelog

User-visible changes go under `## Unreleased`. `make release` turns that
section into the next version and adds its measured impact on coverage and
ntc-templates performance.

## Unreleased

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
