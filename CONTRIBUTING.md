# Contributing

<!-- --8<-- [start:body] -->
Thanks for helping improve TextFSM2. This guide gets you from a fresh
checkout to a passing pull request.

TextFSM2 is a drop-in replacement for
[google/textfsm](https://github.com/google/textfsm) with a Rust core. Its
behavior must stay identical to textfsm, so exactness matters more than speed.

## Set up

You need [uv](https://docs.astral.sh/uv/) and
[rustup](https://rustup.rs/), which installs the Rust version pinned in
`rust-toolchain.toml`.

```sh
make sync                                # build the extension and dev tools
uv run --no-sync prek install            # optional: run checks on every commit
make refs                                # textfsm and ntc-templates submodules
```

`make refs` checks out the reference submodules `reference/textfsm/`
(google/textfsm) and `reference/ntc-templates/` at their pinned commits and
installs `ntc-templates` into your environment. Dependabot proposes newer
upstream commits once a month. `make sync` keeps the `ntc-templates` install
across `uv sync`; after a bare `uv sync`, run
`uv pip install --no-deps -e ./reference/ntc-templates` again.

Use `make sync` rather than a bare `uv sync` to create `.venv`: it asks for the
standard build of the Python in `.python-version` (`3.15+gil`). A bare `3.15`
can resolve to the free-threaded 3.15t when both are installed. For
free-threaded testing, `make test-ft` keeps a separate environment.

The dev container (`.devcontainer/`) keeps its own `.venv`, `.bench` and
`target` in Docker volumes, but the editable build writes the compiled
extension into `python/textfsm2/`, which it shares with your machine. After
working in the container, run `make sync` on your machine again (and the other
way round); it always rebuilds the extension for the platform it runs on.

The code must also build with the minimum Rust in `Cargo.toml`
(`rust-version`), which people building from the sdist may have. CI checks
it; avoid Rust APIs newer than that version.

`uv sync` builds with the fast `editable` Cargo profile. Never benchmark that
build.

## Make a change

1. Fork the repo and create a branch.
2. Make your change. Keep it focused.
3. Add or update tests in `tests/`.
4. Describe user-visible changes under `## Unreleased` in `CHANGELOG.md`.
5. Run the checks below, then open a pull request.

`make help` lists every shortcut used in this guide.

## Run the checks

| Command | What it checks |
|---|---|
| `uv run --no-sync pytest` | Project tests (about 10 seconds) |
| `uv run --no-sync pytest -m ''` | Same, including slow cases |
| `cargo test --lib` | Rust unit tests |
| `uv run --no-sync prek run --all-files` | rustfmt, clippy, ruff, ty, pyrefly, rumdl, typos, zizmor |
| `make reference` | google/textfsm and ntc-templates suites |
| `make differential` | Differential test against upstream textfsm |

CI runs the same checks. Run `make reference` and `make differential` when you
change the parser or the Rust core.

## Keep behavior identical to textfsm

- Anything the Rust core cannot reproduce exactly must fall back to CPython
  `re` or to the Python code paths in `parser.py`. Never trade exactness for
  speed.
- `tests/upstream_textfsm/` is google/textfsm's test suite, vendored verbatim:
  do not edit it (only `conftest.py` is ours).
- The modules in `python/textfsm2/` that derive from google/textfsm
  (`parser.py`, `clitable.py`, `texttable.py`, `terminal.py`, `__init__.py`)
  follow the project's style, like the rest of the code. Their behaviour must
  stay identical to textfsm's: results, exception types and messages.
  Upstream changes are ported by hand and checked with `make upstream`, the
  reference suites and the differential test.
- Never change a public name or signature, not even to satisfy a linter.
- Keep `python/textfsm2/_core.pyi` in sync with `src/lib.rs`.

## Keep free-threaded Python working

TextFSM2 supports free-threaded Python (3.14t and later), and
free-threaded must stay as fast as or faster than the standard build. Code
shared between threads, such as caches and module-level state, must be
thread-safe. `make test-ft` runs the tests on 3.15t under
[gilguard](https://github.com/mikeckennedy/gilguard), which fails if an import
re-enables the GIL; CI does the same on every pull request. The impact comment
on your pull request compares free-threaded and standard performance.

## Benchmark a performance change

Benchmark release builds only:

```sh
scripts/bench/compare.sh                     # textfsm 2.1.1 vs your tree
scripts/bench/compare.sh --ref main -w ntc   # A/B your change against main
```

`make impact` measures coverage and ntc-templates speed against `main` and
writes the same report that CI posts on every pull request that changes code
(`REF=<ref>` compares against another ref). Rust coverage needs
[cargo-llvm-cov](https://github.com/taiki-e/cargo-llvm-cov) and the
`llvm-tools` rustup component.

`make gate ARGS='--base main'` turns the performance goals into pass/fail
checks: TextFSM2 stays well ahead of textfsm, free-threaded Python is as fast
as standard Python, and the change is no more than 5% slower than its base.
CI runs the same checks on every pull request's benchmark results, with a 10%
tolerance on shared runners and the free-threaded vs standard checks reported
but not failing: that ratio depends on the runner's CPU, which varies between
runs. A change that slows free-threading down still fails the free-threaded
"vs base" check. Add `--record` to keep a run in
`scripts/bench/results/`, for example a prototype you measured and rejected.

The published numbers, charts, and tables are refreshed at release time
(`make release`), not in pull requests. To refresh them by hand, run
`make bench-docs`; it overwrites the benchmark sections in `README.md`,
`docs/index.md`, and `docs/reference/benchmarks.md`.

## Write documentation

Docs live in `docs/` and are built with [Zensical](https://zensical.org)
(`zensical.toml`). The top navbar groups pages by what the reader is doing:

- **Get started:** install TextFSM2, parse a first output, move from textfsm.
- **Use:** the template syntax, API, CLI, and settings.
- **Evaluate:** project status, compatibility, benchmarks, and how it works.
- **Project:** contributing and the security policy.

The landing page, `docs/index.md`, says why the project exists and shows its
goals, both included from `README.md`.

To add a page, put it in `nav` and in `[project.plugins.llmstxt.sections]`, both
in `zensical.toml`. The folders in `docs/` don't match the navbar, because
moving a page would change its URL.

Write each fact once. Pages that say what `README.md`, `CONTRIBUTING.md` or
`SECURITY.md` already say include that file's marked section with a
`--8<--` snippet line instead of a copy, so GitHub, PyPI and the site agree.
Keep the `start`/`end` marker comments when you edit those files, and use
absolute GitHub or site URLs for links inside a marked section: the site
cannot resolve repository paths.

Parts of the API reference are built from the code on every docs build by
the macros in `scripts/docs_macros.py`, on pages whose front matter sets
`render_macros: true`. Change the docstrings in `python/textfsm2/` rather
than the generated tables.

Preview the site with `make docs-serve`, and check strict builds with
`make docs` (part of `make check`): a broken link, anchor, include or macro
fails it. Do not edit the content between `<!-- bench-*:start -->` and
`<!-- bench-*:end -->` markers by hand. `update_docs.py` regenerates it.

`.github/workflows/docs.yaml` publishes the site to GitHub Pages on every
push to `main`; pull requests that touch the docs build it in CI.

## Open a pull request

Fill in the pull request template. It lists the checks reviewers expect for
your type of change.

CI runs only on pull requests. Pull requests that change code also get a
comment comparing them with the base branch: coverage, ntc-templates wall
time, CPU time and peak memory, and free-threaded against standard Python. It
updates on every push. These map to the project's goals (README, "Goals"), so
a regression in any of them needs a reason in the pull request.

Report bugs and request features with the
[issue templates](https://github.com/ryanmerolle/textfsm2/issues/new/choose).

## Release (maintainers)

```sh
make refs                     # reference submodules, needed for the benchmarks
make release VERSION=0.2.0    # on a clean, up-to-date main
git push -u origin release/v0.2.0 && gh pr create --fill
gh workflow run release.yaml --ref release/v0.2.0   # optional dry run
# after merging:
sha=$(gh pr list --head release/v0.2.0 --state merged --json mergeCommit --jq '.[0].mergeCommit.oid')
git fetch origin && git tag v0.2.0 "$sha" && git push origin v0.2.0
```

Tag the release pull request's merge commit, not `main`: anything merged
after it would otherwise be published without being reviewed as part of
the release.

`make release` sets the version in `Cargo.toml` (the only place it lives),
measures coverage and ntc-templates performance against the previous release,
refreshes the benchmark docs, turns `## Unreleased` in `CHANGELOG.md` into
the new version with an impact section, runs the benchmark gate and records
the run in `scripts/bench/results/`, and commits it all on a branch. If any
step fails, including the gate (`ARGS=--no-gate` to release anyway), it
restores the files it changed.

Before merging the release pull request, review what `make release`
generated, since none of it is checked by a test:

1. **Unresolved review threads.** Resolve or answer every bot and reviewer
   thread on the pull request (for example, `/coderabbit:autofix` in Claude
   Code).
2. **Generated prose matches its numbers.** Read the `bench-*` blocks in
   `README.md`, `docs/index.md` and `docs/reference/benchmarks.md` against
   their tables. A sentence that explains a slowdown or claims "as fast or
   faster" must still be true. Wording problems are fixed in
   `scripts/bench/update_docs.py`, then the docs are regenerated from the same
   run with `uv run --no-sync python scripts/bench/update_docs.py --from-json
   .bench/results/summary.json` (no new measurement). Never edit a `bench-*`
   block by hand.
3. **Changelog against docs.** The `### Impact` section of `CHANGELOG.md`
   comes from the gate run (`scripts/bench/results/`), and the docs come from
   a separate `update_docs.py` run, so their figures differ within noise. Any
   larger gap means one of the runs went wrong. A release pull request is
   never regenerated: close it, delete its branch (`git push origin --delete
   release/vX.Y.Z` and `git branch -D release/vX.Y.Z`), and run
   `make release` again from a clean `main`.
4. **Goals still hold.** Any ✗ in the free-threaded or performance tables
   misses a goal (README, "Goals"). Either fix it before tagging, or say so in
   the pull request and confirm that the floor that let it pass in
   `scripts/bench/gate.py` has its measurement and reason.
5. **Version agrees.** The version in `Cargo.toml`, the `## X.Y.Z` heading in
   `CHANGELOG.md` and the branch name all match. `release.yaml` checks the
   tag against the first two.
6. **Checks pass.** CI is green (`ci-success`), and for any fix made on the
   branch, `uv run --no-sync prek run --all-files` and
   `uv run --no-sync pytest` pass locally.

The tag starts `.github/workflows/release.yaml`, which runs the slow
conformance suites, builds and tests the wheels, publishes to PyPI, creates
the GitHub release from the changelog section, and deploys the docs.

The dry run builds and tests every wheel without publishing. It is worth it
after Dependabot has updated actions in `release.yaml`, which pull requests
do not exercise.

By contributing, you agree that your work is licensed under the Apache License
2.0.
<!-- --8<-- [end:body] -->
