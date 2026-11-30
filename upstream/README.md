# Upstream behaviour

textfsm2 must behave exactly like [google/textfsm](https://github.com/google/textfsm).
Where textfsm's released version (2.1.1) and its main branch disagree,
textfsm2 has to pick one. This folder records each of those cases as a
standalone repro, so the choice is visible, checked and reproducible.

| Issue | textfsm 2.1.1 | textfsm main | textfsm2 | Repro |
|---|---|---|---|---|
| [#149](https://github.com/google/textfsm/pull/149) backslash in a Value name | raw `re.error` | `TextFSMTemplateError` | main | [repro](repros/issue_149_backslash_value_name.py) |
| [#151](https://github.com/google/textfsm/pull/151) non-participating alternation group | assigns `None` | leaves the Value unchanged | **2.1.1** by default; main with `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1` | [repro](repros/issue_151_nonparticipating_group.py) |
| [#152](https://github.com/google/textfsm/pull/152) `LabelValueTable()` default label | `TableError` | first column | main | [repro](repros/issue_152_label_value_table_default.py) |
| [#153](https://github.com/google/textfsm/pull/153) `textfsm --help` | `NameError` | prints the usage | main | [repro](repros/issue_153_cli_help.py) |

textfsm2 follows main except for #151: that change is unreleased and breaks
28 ntc-templates tests. The user-facing explanation is
[docs/explanation/compatibility.md](../docs/explanation/compatibility.md).

## Running the repros

```sh
make refs                                 # the textfsm submodule (main and v2.1.1)
uv run --no-sync python upstream/run.py   # every repro, every implementation
```

`run.py` prints a table of outcomes and fails if any differs from the
`EXPECTED` outcomes a repro declares; `tests/test_upstream_repros.py` runs the
same checks with the project tests. One repro on its own:

```sh
PYTHONPATH=textfsm python -P upstream/repros/issue_151_nonparticipating_group.py   # textfsm main
python upstream/repros/issue_151_nonparticipating_group.py --textfsm2
```

## Adding a case

When upstream changes behaviour (a new release, a fix on main) or you find an
upstream bug that textfsm2 has to reproduce or deliberately not reproduce:

1. Add `repros/issue_<number>_<slug>.py` with `ISSUE`, `TITLE`, `EXPECTED`
   (one outcome per implementation in `run.py`) and `observe(textfsm)`,
   which returns a short string. Copy an existing repro.
2. Add a row to the table above, and explain user-visible differences in
   `docs/explanation/compatibility.md`.
3. If it changes what the differential test treats as a known difference,
   update `known_divergence()` in `tests/differential.py`.
