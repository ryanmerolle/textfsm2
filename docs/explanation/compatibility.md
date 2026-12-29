# Compatibility

`textfsm2` matches [google/textfsm](https://github.com/google/textfsm)'s
latest release, 2.1.2, and the bug fixes on its main branch. Its one
intentional design difference is how the package is named; it also keeps a
switch back to textfsm 2.1.1's handling of non-participating capture groups.

## Package layout (`httpx2` model)

`textfsm2` installs under the module name `textfsm2` rather than
overwriting `textfsm` in `site-packages`. This lets tools and libraries that
declare a dependency on `textfsm` (such as `ntc-templates` and `netmiko`)
coexist in the same environment with standard dependency resolution. Applications
can switch explicitly with `import textfsm2 as textfsm` or redirect
third-party `import textfsm` calls process-wide via `textfsm2.alias_textfsm()`.

## Non-participating alternation groups (#151)

[google/textfsm#151](https://github.com/google/textfsm/pull/151), released in
textfsm 2.1.2, stopped assigning `None` to a `Value` whose named group sits in
an alternation branch that did not match. It changes the results of 28
`ntc-templates` 9.4.0 tests, whose reference data still expects 2.1.1's
results (27 tests on ntc-templates' main branch as of 2026-12-28).

`textfsm2` follows **textfsm 2.1.2** by default, so upstream `textfsm`'s own
test suite passes unmodified (117 tests on Linux; one Windows-only test is
skipped there). Up to version 0.1.1, `textfsm2` defaulted to 2.1.1's
behaviour, because the change was not yet released.

If your templates or stored results depend on 2.1.1's `None` (as
`ntc-templates`' reference data does), keep that behaviour with
`SKIP_NONPARTICIPATING_GROUPS = False` or
`TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=0` (see
[Configure cache and compatibility](../how-to/configuration.md)). textfsm2's
own CI runs the `ntc-templates` suite that way.

## Post-2.1.1 fixes included

Every other bug fix since textfsm 2.1.1, released in 2.1.2 or on
`google/textfsm`'s main branch, is included out of the box
([upstream/](https://github.com/ryanmerolle/textfsm2/tree/main/upstream) has a
repro for each one that a script can show):

- **#149** (2.1.2): Backslashes in `Value` names raise `TextFSMTemplateError`
  instead of failing later in `re.sub` or building a mangled template.
- **#152** (2.1.2): `LabelValueTable`'s default label behaviour is fixed.
- **#153** (2.1.2): The `textfsm2 --help` CLI entrypoint prints help cleanly
  instead of crashing.
- **#154** (2.1.2): A `Value` regex may end in an escaped backslash, as in
  `Value beer (boo\\)`; only an odd number of backslashes escapes the closing
  parenthesis.
- **#158** (2.1.2): `TextTable.sort()` sorts columns that mix numbers with
  text (numbers first) or hold `List` values, instead of raising `TypeError`.
- **#161** (main): `TextTable.extend()` (and so `CliTable.ParseCmd` with
  several templates) indexes the other table by key instead of scanning it
  for every row.
- **#162** (main): Paging empty text no longer divides by zero.
- **#163** (main): The Windows pager reads keys as `str`.
- **#164** (main): `CliTable.ParseCmd` accepts `templates` as a list of names
  as well as a `:`-separated string.
- **#180** (main): The POSIX pager no longer closes `sys.stdin` when no
  `/dev/tty` is available.

## Free-threaded Python

TextFSM2 supports free-threaded CPython (3.14t, 3.15t). Releases include
`cp314t` and `cp315t` wheels next to the abi3 wheel, the extension declares
that it does not need the GIL, and every pull request runs the test suite on
3.15t under [gilguard](https://github.com/mikeckennedy/gilguard), which fails
if any import turns the GIL back on.

Thread safety is tested directly: `tests/test_free_threading.py` parses the
same inputs from many threads, through `TextFSM` and through ntc-templates
`parse_output`, and requires results identical to a sequential run.

The goal is that free-threaded Python is never slower than the standard
build. Pull requests report the comparison in their impact comment, and each
release publishes it in the
[benchmarks](../reference/benchmarks.md#free-threaded-python).

## Differential verification

Every change is verified against:

- Upstream [google/textfsm](https://github.com/google/textfsm)'s test suite.
- All 7,810 tests in
  [ntc-templates](https://github.com/networktocode/ntc-templates).
- Randomized differential testing (`tests/differential.py`) comparing outputs,
  exceptions, and internal FSM state against upstream `textfsm` across valid,
  foreign, non-ASCII, and fuzzed broken templates.
