---
name: port-upstream-fix
description: >-
  Port a google/textfsm change (a bug fix, behaviour change or new test) into
  textfsm2 by hand: decide whether textfsm2 follows it, find where the
  behaviour lives (Python modules and the Rust core), rewrite it in the
  project's style, record it in upstream/, and prove behaviour still matches
  textfsm. Use this whenever upstream textfsm changes, for example "port
  google/textfsm#160", "upstream fixed X, do we need it?", a Dependabot PR
  that bumps reference/textfsm, a diff between textfsm main and 2.1.1, or a
  bug report that textfsm2 differs from a newer textfsm, even if the user does
  not say "port".
---

# Port a google/textfsm change into textfsm2

textfsm2's modules derived from google/textfsm (`python/textfsm2/` `parser.py`,
`clitable.py`, `texttable.py`, `terminal.py`, `__init__.py`) follow the
project's style, not upstream's, so an upstream patch cannot be merged or
cherry-picked: every line differs. Much of the behaviour also lives in the
Rust core. Port each change by meaning, then prove the result. What must stay
identical to textfsm is behaviour: results, exception types, exception
messages character for character, and the public API (AGENTS.md,
"Invariants").

Work through the steps in order; each one feeds the next.

## 1. Understand the upstream change

The pinned checkout is `reference/textfsm` (`make refs`). google/textfsm's
development branch is named `master` on GitHub; the project's docs call it
"main". Fetch what you need:

```sh
# make refs clones at depth 1: fetch the full history so older fixes and the
# pin check work
if [ "$(git -C reference/textfsm rev-parse --is-shallow-repository)" = true ]; then
  git -C reference/textfsm fetch --unshallow origin master
else
  git -C reference/textfsm fetch origin master
fi
git -C reference/textfsm log --oneline HEAD..FETCH_HEAD   # what is new
git -C reference/textfsm show <sha>                        # one change
```

Classify it before touching code:

- **Behaviour**: `textfsm/parser.py`, `clitable.py`, `texttable.py`,
  `terminal.py`. Note every exception message it adds or changes.
- **Tests only**: `tests/`, `testdata/`. These still matter: they are
  vendored into `tests/upstream_textfsm/` (step 5).
- **Packaging or CI**: usually nothing to port.

A Dependabot PR that bumps `reference/textfsm` can carry several changes;
handle each one on its own.

## 2. Decide whether textfsm2 follows it

textfsm2 follows textfsm's main branch. One change so far,
google/textfsm#151, changes results that ntc-templates' reference data
relies on: textfsm2 defaulted to 2.1.1's behaviour while it was unreleased,
then followed it once textfsm 2.1.2 shipped it, keeping a switch back
(`TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0`). Use the same test for a new
change:

- A plain bug fix that cannot change correct results: follow it.
- A change to results that published templates rely on: check with
  `make reference` after porting. If the ntc-templates suite breaks, stop
  and ask the maintainer whether to follow upstream (with a switch back, as
  for #151) or keep the earlier behaviour by default for now.

Write the decision down; it goes into `upstream/` in step 5.

## 3. Find where the behaviour lives in textfsm2

Search for the upstream function name and for the exact message text, in both
languages. A parser change often needs both a Python and a Rust edit, because
textfsm2 runs templates natively and keeps Python paths as fallbacks:

```sh
grep -rn "Invalid state name" python/textfsm2 src
```

| Upstream behaviour | textfsm2 |
|---|---|
| Template parsing and validation, `TextFSMTemplateError` messages | `src/template.rs`, and `python/textfsm2/parser.py` |
| Matching, the FSM loop, record handling, `TextFSMError` | `src/engine.rs` and the Python paths in `parser.py` (used with custom options, hooks and fallbacks) |
| Regex handling | `src/pyre.rs` (CPython `re` semantics; anything it cannot reproduce falls back to `re`) |
| `clitable.py`, `texttable.py`, `terminal.py` | the same modules in `python/textfsm2/`, including textfsm2's fast paths (e.g. `IndexTable._GetRowMatchFast`, `TextTable.Append`): change them consistently |

## 4. Port it

- Rewrite the change in project style (`ruff format`, the ruff rules); keep
  messages and exception types exactly as upstream has them.
- Never change a public name or signature, not even to satisfy a linter.
- Mark ported code with the upstream reference, e.g.
  `# google/textfsm#160: ...`, so the next port can find it.
- Rust: follow AGENTS.md (no `unwrap`/`expect` in production code, no
  `unsafe`, the minimum Rust in Cargo.toml). If the extension's API changes,
  update `python/textfsm2/_core.pyi` (`tests/test_stubs.py` checks it).
- If step 2 calls for a switch between the old and new behaviour, add it the
  way #151 did (`SKIP_NONPARTICIPATING_GROUPS` and its environment variable)
  and document it in `docs/how-to/configuration.md`.

## 5. Record it and update the tests

- **Repro**: add `upstream/repros/issue_<number>_<slug>.py` with `ISSUE`,
  `TITLE`, `EXPECTED` (an outcome for each implementation in `IMPLS` in
  `upstream/run.py`: each release, `main`, `textfsm2`, `textfsm2-opt-out`)
  and `observe(textfsm)`; copy an existing repro. Add its
  row to the table in `upstream/README.md`.

- **Submodule pin**: the repros and the reference suites must see the
  change, so the pin has to contain it. Never move the pin backwards: an older
  pin silently drops upstream changes the suites already cover. If the pin
  already contains the change, keep it; otherwise move it forward to the
  upstream head fetched in step 1 (which may bring in other upstream changes:
  port or record those too):

  ```sh
  git -C reference/textfsm merge-base --is-ancestor <sha> HEAD && echo "pin has it"
  git -C reference/textfsm checkout FETCH_HEAD && git add reference/textfsm
  ```

- **Vendored upstream tests**: if upstream changed `tests/` or `testdata/`,
  copy them verbatim into `tests/upstream_textfsm/` (never edit the copies)
  and update the `Source: ... at <sha>` line in its `conftest.py`. A new test
  that textfsm2's switch-back mode (or a behaviour it does not follow by
  default) contradicts goes in the `ISSUE_151_TESTS`-style lists there and in
  the Makefile's `reference` target.

- **Differential test**: if textfsm 2.1.1 and main now differ and textfsm2
  follows main, teach `known_divergence()` in `tests/differential.py` to
  recognise it (the 2.1.1 run uses `--allow-known`).

- **Project tests**: add a test for any textfsm2-specific code you touched
  (fast paths, Rust and Python agreeing).

## 6. Prove behaviour still matches textfsm

Run all of these; the project tests alone do not prove exactness:

```sh
uv run --no-sync pytest -q -m ''   # project tests, slow cases included
make test-ft                       # free-threaded 3.15t
cargo test --lib                   # if src/ changed
make upstream                      # every repro, textfsm 2.1.1 and 2.1.2 vs main vs textfsm2
make reference                     # upstream textfsm suite and ntc-templates suite
make differential                  # against textfsm main
uv run --no-sync prek run --all-files
```

Against the released 2.1.1 as well (the release workflow runs this):
`make upstream` extracts it to `.bench/upstream/v2.1.1`, then

```sh
.venv/bin/python -P tests/differential.py --ref .bench/upstream/v2.1.1/textfsm/parser.py \
  --keep-nonparticipating --allow-known --templates reference/ntc-templates/ntc_templates/templates \
  --inputs reference/ntc-templates/tests --jobs 0
```

If the change touches a hot path (the Rust engine, `parser.py`'s record
handling, `CliTable` lookups), run `make gate ARGS='--base main'` on release
builds.

## 7. Document it

- `CHANGELOG.md`, under `## Unreleased`, for any user-visible change.
- `docs/explanation/compatibility.md`: add the fix to "Post-2.1.1 fixes
  included", or explain a deliberate difference the way #151 is explained.
- The PR description: the upstream PR or commit, the decision from step 2,
  and the evidence from step 6 (suite counts, differential result).

## Done when

- The repro passes for all four implementations and `upstream/README.md` has
  its row.
- `make upstream`, `make reference`, both differential runs and the project
  tests pass, and `prek` is clean.
- The submodule pin, the vendored tests, the changelog and the compatibility
  docs agree with the decision.
