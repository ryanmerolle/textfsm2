# TextFSM2

Drop-in replacement for google/textfsm (`import textfsm2 as textfsm`, plus
`textfsm2.alias_textfsm()`) with a Rust core (`src/`, built by maturin into
`textfsm2._core`). See README.md for the design.

## Goals

Judge changes against these (README.md, "Goals"), never at the expense of
exactness (see Invariants):

1. Faster TextFSM parsing for ETL workflows.
2. Threads and free-threaded Python, with free-threaded as fast as or faster
   than standard Python.
3. Less CPU time and memory per parse.
4. A well-built first Rust-core package (the maintainer is new to Rust: favour
   clear, idiomatic, well-commented Rust over clever code).

The PR impact comment (`scripts/impact.py`) measures 1–3 on every code change:
wall time, CPU time, peak memory, free-threaded vs standard, and coverage.

## Commands

- `make sync` (`uv sync --python 3.15+gil --group dev`): build the extension
  (fast `editable` profile) and the tools. Create `.venv` this way: a bare
  `uv sync` can pick the free-threaded 3.15t when both are installed
- `uv run --no-sync pytest`: project tests (~10 s); `-m ''` includes slow cases
- `cargo test --lib`: Rust unit tests
- `uv run --no-sync prek run --all-files`: all lint and format checks, as in CI
  (includes `ty` and `pyrefly`; `textfsm2._core` is typed by
  `python/textfsm2/_core.pyi`, keep it in sync with `src/lib.rs`:
  `tests/test_stubs.py` fails on any difference in names or parameters)
- `scripts/bench/compare.sh [--ref REF] [-w WORKLOAD]`: hyperfine comparison
  on release builds
- `make impact [REF=main]`: coverage and ntc-templates speed against a ref,
  the same report CI posts on pull requests (`scripts/impact.py`)
- `make gate ARGS='--base main'`: benchmark gate, pass/fail checks of the
  performance goals on release builds (`scripts/bench/gate.py`; floors and
  the measurements behind them are documented there). CI runs it on the PR's perf
  results. `--record` keeps the run in `scripts/bench/results/`
- `make upstream`: the upstream repros (`upstream/`), textfsm 2.1.1 and 2.1.2
  vs main vs textfsm2, for every case where upstream's versions disagree
- `make deny`: `cargo deny check` against `deny.toml` (advisories, licenses,
  duplicate crates); CI's `deny` job
- `make sdist`: build the sdist and check its contents
  (`scripts/check_sdist.py`; CI's `sdist` job). The sdist is an allowlist,
  `include` in Cargo.toml's `[package]`: new files stay out unless added there
- `make release VERSION=X.Y.Z`: prepare a release (`scripts/release.py`).
  The full procedure, including the review of the release pull request, is
  in CONTRIBUTING.md, "Release (maintainers)" (skill: `.agents/skills/release`)
- `make refs`: check out the reference submodules `reference/textfsm/` and
  `reference/ntc-templates/` (pinned commits, bumped monthly by Dependabot)
  and install ntc-templates; needed for the reference suites, benchmarks and
  `make impact`. `make sync` reinstalls ntc-templates after `uv sync`; after
  a bare `uv sync`, run `uv pip install --no-deps -e ./reference/ntc-templates`

## Project layout notes

- Naming, as with google/textfsm's "TextFSM": the project is **TextFSM2** in
  titles, headings and prose (docs, README, `site_name`); the package, import,
  CLI and PyPI name is `textfsm2` (in code formatting). Benchmark tables and
  charts compare packages, so they say `textfsm2` against `textfsm 2.1.1`.
- `Cargo.toml` declares `rust-version` (the minimum for sdist builds, checked
  by CI's `msrv` job); do not use newer Rust APIs than that.
- The version lives only in `Cargo.toml`; `pyproject.toml` declares it
  `dynamic` and maturin reads it from there.
- Dependency groups: `dev` (the default) includes `lint`, `test`, `bench` and
  `reference`; `docs` is separate. CI installs only the group a job needs.
- CI is `.github/workflows/ci.yaml` (pull requests only; `ci-success` is the
  required check). There are no scheduled runs: the slow conformance suites
  run in `release.yaml` when a `v*` tag is pushed.
- Write user-visible changes under `## Unreleased` in `CHANGELOG.md`.
- `upstream/` records each case where textfsm 2.1.1 and main disagree, with
  a repro and the choice textfsm2 makes; add one when upstream changes
  behaviour (see its README).
- `scripts/bench/results/` keeps benchmark runs (every release records one).
  Compare results only from the same machine.
- Build flags go in `.cargo/config.toml`, each with the measurement that
  justified it; never in ad-hoc `RUSTFLAGS`.
- No `unwrap()`/`expect()` in production Rust (clippy `unwrap_used`,
  `expect_used`; tests are exempt via `clippy.toml`): a panic reaches Python
  as `PanicException`, not a textfsm error. Return an error or restructure;
  where an invariant established elsewhere guarantees the value, use
  `#[expect(clippy::expect_used, reason = "...")]` naming that invariant.
  `unsafe_code` is denied outside the test-only memory harness.

## Invariants

- Behaviour must stay identical to textfsm (main branch, which includes the
  2.1.2 release; `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0` keeps 2.1.1's #151
  behaviour, which ntc-templates' reference data expects). Anything the Rust
  core cannot reproduce exactly falls back to CPython `re` or the Python code
  paths kept in `parser.py`. Never trade exactness for speed.
- Prove changes with the reference suites (README, "Reference suites") and
  `tests/differential.py`, not only the project tests.
- `tests/upstream_textfsm/` is google/textfsm's test suite, vendored verbatim
  (only `conftest.py` is ours; ruff and the type checkers skip it). Do not
  edit the vendored files.
- `python/textfsm2/{__init__,clitable,parser,terminal,texttable}.py` derive
  from google/textfsm but follow the project's style (`ruff format` and the
  ruff rules, with the per-file exclusions in `ruff.toml`). What must stay
  identical to textfsm is behaviour: results, exception types and messages,
  and the public API. Public names must not change (`textfsm2/__init__.py`
  star-exports `parser`); never change a signature (e.g. keyword-only
  booleans) to satisfy a linter. Since the layout differs from upstream's,
  port upstream changes by hand and prove them with `make upstream`, the
  reference suites and `tests/differential.py`.
- Benchmark only release builds (`compare.sh`, `gate.py`), never the editable
  build. Do not lower a floor in `scripts/bench/gate.py` to make a change
  pass; a lower floor needs a measurement and a reason next to it.
- Free-threaded Python (3.15t) is a first-class target: the module keeps
  `gil_used = false`, code shared between threads must stay thread-safe
  (`tests/test_free_threading.py`), CI runs the suite on 3.15t under
  `pytest -p gilguard`, and free-threaded must be as fast as or faster than
  standard Python on every benchmark (the PR impact comment and
  `docs/reference/benchmarks.md` show it). Benchmarks compare on the Python in
  `.python-version` only; request the standard build as `3.15+gil`, since a
  bare `3.15` can resolve to 3.15t.
