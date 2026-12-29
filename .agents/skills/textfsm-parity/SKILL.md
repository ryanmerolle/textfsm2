---
name: textfsm-parity
description: >-
  Bring textfsm2 to parity with the latest google/textfsm release and main
  branch: find the newest release, list every upstream change since the
  reference pin, compare features, syntax, errors, CliTable/TextTable/
  terminal behaviour and the public API, port the gaps (with
  port-upstream-fix), keep textfsm2's intentional differences, and open one
  pull request with a parity table. Use this for "is textfsm2 up to date with
  textfsm?", "textfsm X.Y.Z is out", "parity with upstream", a periodic
  upstream audit, or a Dependabot bump of reference/textfsm that brings
  several changes, even if the user does not say "parity".
---

# Bring textfsm2 to parity with google/textfsm

This skill is the audit around [port-upstream-fix](../port-upstream-fix/SKILL.md):
it finds what changed upstream and what textfsm2 lacks, then hands each
change to that skill to port, and ends with one pull request that shows the
whole picture. Read AGENTS.md ("Invariants") first: behaviour must match
textfsm exactly, results, exception types, messages and the public API.

## 1. Find the latest release and main

Ask PyPI for the newest release, then fetch upstream's full history and tags
into the submodule. `gh api repos/google/textfsm/...` can be refused in agent
sessions that only have this repository; plain git and PyPI work:

```sh
curl -s https://pypi.org/pypi/textfsm/json | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d['info']['version']); \
   print({v: f[0]['upload_time'] for v, f in d['releases'].items() if f})"
make refs
git -C reference/textfsm fetch --unshallow --tags origin master 2>/dev/null \
  || git -C reference/textfsm fetch --tags origin master
PIN=$(git -C reference/textfsm rev-parse HEAD)     # what textfsm2 is pinned to
LATEST=v2.1.2                                       # the newest tag from PyPI
git -C reference/textfsm log --oneline $PIN..$LATEST          # released since the pin
git -C reference/textfsm log --oneline $LATEST..FETCH_HEAD    # on main since the release
git -C reference/textfsm merge-base --is-ancestor $PIN $LATEST && echo "pin is in the release"
```

google/textfsm keeps no changelog file and its GitHub releases have little
text: the commit log between tags is the changelog. Also check whether the
release now contains changes textfsm2 treats as unreleased (`upstream/`
lists them): when 2.1.2 shipped #151, the premise "unreleased" behind
textfsm2's 2.1.1 default became false.

## 2. Classify every upstream change

For each commit, read `git show <sha>` and sort it:

| Kind | Files | What to do |
|---|---|---|
| Behaviour | `textfsm/{parser,clitable,texttable,terminal}.py` | port it (step 4) |
| Tests only | `tests/`, `testdata/` | vendor verbatim (step 4) |
| Packaging, CI, version bump | `setup.*`, `pyproject.toml`, `.github/` | nothing to port; say so in the PR |

Note for each behaviour change whether it is in the latest release or only
on main, and every exception message it adds or changes.

## 3. Compare feature by feature

Work through the whole checklist, not only the changed lines: a parity
audit also catches gaps an earlier port missed. Record each row as
**same**, **gap** (to port), or **intentional** (step 5).

- **Public API**: run the API diff. It imports both packages in separate
  interpreters and reports names upstream has that textfsm2 lacks, and
  parameters (names, kinds, defaults) that differ; annotations are ignored.

  ```sh
  uv run --no-sync python .agents/skills/textfsm-parity/scripts/api_diff.py --ref reference/textfsm
  ```

- **Template syntax** (`parser.py`): the Value line (`Value [options] name
  (regex)`, name length and characters, the `()` pair check), comments,
  state names and reserved states (`Start`, `End`, `EOF`), rule lines
  (`^regex`, `${var}` and `$var` substitution, `$$`), the `->` action syntax.

- **Value options**: `Filldown`, `Fillup`, `Key`, `List`, `Required`, and
  custom `TextFSMOptions` subclasses (`GetOption`, `ValidOptions`).

- **Rule actions**: line actions `Next`/`Continue`, record actions
  `Record`/`NoRecord`/`Clear`/`Clearall`, state transitions, `Error` with and
  without a message, and the combinations upstream rejects.

- **Errors**: `Error`, `UsageError`, `TextFSMError`, `TextFSMTemplateError`,
  `CliTableError`, `TableError`, `IndexTableError`; grep each upstream
  message in `python/textfsm2` and `src/` (Rust raises many of them).

- **Parsing API**: `ParseText` (`eof=`), `ParseTextToDicts`, `Reset`,
  `GetValuesByAttrib`, `header`, `values`, `states`, `state_list`,
  `value_map`, `_cur_state`, `MAX_NAME_LEN`.

- **CliTable / IndexTable** (`clitable.py`): index file reading, `[[ ]]`
  completion, `ParseCmd` (`attributes`, `templates`), superkeys,
  `KeyValue`, `sort`, `LabelValueTable`, and textfsm2's fast paths there.

- **TextTable / Row** (`texttable.py`): construction, `Append`, `NewRow`,
  `AddColumn`, `Remove`, `Filter`, `Map`, `sort`, `extend`, `RowWith`,
  `CsvToTable`, `FormattedTable`, `LabelValueTable`, `table` text form.

- **terminal.py**: `Pager`, `AnsiText`, `StripAnsiText`, `EncloseAnsiText`,
  `LineWrap`, `_GetChar` on POSIX and Windows.

- **CLI**: `textfsm2 template input` against `python -m textfsm.parser`
  (`--help`, output, exit codes).

- **Suites**: upstream's tests vendored in `tests/upstream_textfsm/` at the
  new head, ntc-templates, the differential test.

## 4. Port the gaps

Follow [port-upstream-fix](../port-upstream-fix/SKILL.md) steps 2 to 5 for
each behaviour change: decide, find the Python and Rust code, port by
meaning, add a repro in `upstream/` for every change a short script can
show, mark code with `# google/textfsm#NNN`. Then, once for the whole set:

- Move the `reference/textfsm` pin forward to the newest commit you ported
  (normally upstream's main head), never backwards.
- Copy upstream's `tests/` and `testdata/` verbatim into
  `tests/upstream_textfsm/` and update the `Source: ... at <sha>` line in
  its `conftest.py`.
- If there is a new release, add it to `RELEASES` in `upstream/run.py` and
  to every repro's `EXPECTED`, so `make upstream` shows each release
  (`tests/test_upstream_repros.py` checks every repro declares every
  implementation).
- Teach `known_divergence()` in `tests/differential.py` about each change
  that makes 2.1.1-era output differ (the release workflow runs the
  differential against 2.1.1 with `--allow-known`).

## 5. Keep the intentional differences

Read README.md ("Goals"), `docs/explanation/compatibility.md`,
`upstream/README.md` and AGENTS.md before calling anything a gap. These are
deliberate and must not be "fixed" toward upstream:

- The package is `textfsm2` beside `textfsm`, with `alias_textfsm()`;
  `__version__` is textfsm2's own; extra names such as `_core`,
  `SKIP_NONPARTICIPATING_GROUPS` and `alias_textfsm` are additions.
- google/textfsm#151: textfsm2 follows 2.1.2 by default and keeps a switch
  back to 2.1.1's behaviour (`TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0`), which
  CI uses for the ntc-templates suite, whose reference data expects 2.1.1.
- The Rust core, the caches and the fast paths: different code, identical
  results.
- Benchmarks and the release gate compare against textfsm 2.1.1; moving that
  baseline is a release decision, not part of a parity PR.

When a release undermines the reason for a difference (for example, the
change it postponed is now released), do not flip it on your own: measure
what flipping would do (the ntc-templates suite in each mode, pinned and on
ntc-templates main), and ask the maintainer before you change the default.
When 2.1.2 released #151, the maintainer chose to follow it and keep the
switch back.

## 6. Verify

Run port-upstream-fix step 6 in full (project tests with slow cases,
`make test-ft`, `cargo test --lib`, `make upstream`, `make reference`,
`make differential`, the 2.1.1 differential, `prek`), plus the API diff.
Rebuild the extension first (`make sync`) after any change in `src/`: the
editable build does not rebuild on import.

## 7. Write the pull request

Branch from current `main`, add the changes under `## Unreleased` in
`CHANGELOG.md`, update `docs/explanation/compatibility.md` ("Post-2.1.1
fixes included") and the table in `upstream/README.md`. Open one pull
request; follow `.github/pull_request_template.md` and put this first:

- What upstream release and main commit it reaches, and the pin move.

- A parity table, one row per upstream change or checklist area that
  changed, plus one row for the API diff:

  | Feature | Upstream (release) | textfsm2 before | textfsm2 after |
  |---|---|---|---|
  | #154 escaped `\\` ending a Value regex | accepted (2.1.2) | rejected | accepted |

- Intentional differences kept, each with its reason, and what was left
  out (packaging-only commits, untestable platform changes) and why.

- Evidence: suite counts, `make upstream` table, differential results, the
  API diff result.

- Decisions for the maintainer, stated as questions.

Then watch CI and fix failures; do not merge.
