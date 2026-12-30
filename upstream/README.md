# Upstream behaviour

textfsm2 must behave exactly like [google/textfsm](https://github.com/google/textfsm).
Where textfsm's releases (2.1.1 and 2.1.2, the latest) and its main branch
disagree, textfsm2 has to pick one. This folder records each of those cases
as a standalone repro, so the choice is visible, checked and reproducible.

| Issue | textfsm 2.1.1 | textfsm 2.1.2 | textfsm main | textfsm2 | Repro |
|---|---|---|---|---|---|
| [#149](https://github.com/google/textfsm/pull/149) backslash in a Value name | raw `re.error` | `TextFSMTemplateError` | as 2.1.2 | 2.1.2 | [repro](repros/issue_149_backslash_value_name.py) |
| [#151](https://github.com/google/textfsm/pull/151) non-participating alternation group | assigns `None` | leaves the Value unchanged | as 2.1.2 | 2.1.2 by default; 2.1.1 with `TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0` | [repro](repros/issue_151_nonparticipating_group.py) |
| [#152](https://github.com/google/textfsm/pull/152) `LabelValueTable()` default label | `TableError` | first column | as 2.1.2 | 2.1.2 | [repro](repros/issue_152_label_value_table_default.py) |
| [#153](https://github.com/google/textfsm/pull/153) `textfsm --help` | `NameError` | prints the usage | as 2.1.2 | 2.1.2 | [repro](repros/issue_153_cli_help.py) |
| [#154](https://github.com/google/textfsm/pull/154) escaped backslash ending a Value regex | `TextFSMTemplateError` | accepted | as 2.1.2 | 2.1.2 | [repro](repros/issue_154_escaped_backslash_value_regex.py) |
| [#158](https://github.com/google/textfsm/pull/158) `sort()` on a column of numbers and text | `TypeError` | numbers first | as 2.1.2 | 2.1.2 | [repro](repros/issue_158_sort_mixed_columns.py) |
| [#162](https://github.com/google/textfsm/pull/162) paging empty text | `ZeroDivisionError` | `ZeroDivisionError` | 100% shown | main | [repro](repros/issue_162_pager_empty_text.py) |
| [#164](https://github.com/google/textfsm/pull/164) `ParseCmd(templates=[...])` | `AttributeError` | `AttributeError` | accepted | main | [repro](repros/issue_164_clitable_template_list.py) |

textfsm2 follows main in every case. For #151, released in 2.1.2, it keeps a
switch back to 2.1.1's behaviour, because ntc-templates' reference data still
expects it (28 tests of ntc-templates 9.4.0). The user-facing explanation is
[docs/explanation/compatibility.md](../docs/explanation/compatibility.md).

Three fixes on main have no repro, because a short script on Linux cannot
show a difference; the vendored upstream tests (`tests/upstream_textfsm/`)
cover them:
[#161](https://github.com/google/textfsm/pull/161) (`TextTable.extend`
indexes rows by key; same results), [#163](https://github.com/google/textfsm/pull/163)
(the Windows pager reads keys as `str`) and
[#180](https://github.com/google/textfsm/pull/180) (the POSIX pager no longer
closes `sys.stdin` when it falls back to it).

## Running the repros

```sh
make refs                                 # the textfsm submodule (main, v2.1.1 and v2.1.2)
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
